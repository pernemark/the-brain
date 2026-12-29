"""The kit's rules for whether a source still gives an item as it was read
(``docs/work/M12-99.md`` decision 6). Which one applies follows from the connector and the scenario.

* ``still-gives``, a connector with the call: after each step, once its changes were read, all items
  reported so far are asked together in three orders, each in the revision last reported. A live one
  must be given and a deleted one (asked with its last ref) must not; the answer never names another
  id. An item whose content the step changed is then asked in the revision of before, beside the
  others, and must not be given. After the last step every live item is asked at another path than
  its own, at its revision, and must not be given: the core relies on the path being compared
  (M12-100). An item the step lists in ``denied`` or ``failing`` may be answered
  either way. With the scenario's rate limit on the call raises ``RateLimited``, and with it off it
  answers as before.
* ``one-answer`` in its place, for a scenario with ``one_answer``: every ref asked for is given, a
  deleted one and a revision of before too, and every evidence, in every step, names exactly
  ``public``. An item without evidence is no breach.
* ``fetch-live``, a connector without the call: an instance that has fetched an item and is asked
  for it again after the step changed its content, with nothing in between, gives the new revision
  or an error, never the old one.

Messages name an item only as ``Checks.label`` does.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from typing import TYPE_CHECKING, cast

from brain.core.connector_api import (
    MAX_STILL_GIVES,
    Connector,
    ItemRef,
    PermissionEvidence,
    RateLimited,
    StillGives,
)
from brain.testing.connector_contract_checks import Checks
from brain.testing.connector_contract_evidence import check_evidence
from brain.testing.connector_contract_failure import VALUE_TYPE, ContractFailure
from brain.testing.connector_contract_limit import LimitSwitch, maybe_await

if TYPE_CHECKING:
    from brain.testing.connector_contract import Step

__all__ = ["StillRule"]

STILL = "still-gives"
ONE = "one-answer"
LIVE = "fetch-live"
_PUBLIC = frozenset({"public"})


class StillRule:
    """The rules over one run: ``before_step`` and ``after_apply`` around the step's change of the
    source, ``step`` once its changes were read and checked, ``end`` after the last."""

    def __init__(
        self, checks: Checks, make_connector: Callable[[], Connector], one_answer: bool
    ) -> None:
        self.checks = checks
        self.make = make_connector
        self.one_answer = one_answer
        probe = make_connector()
        self.has_call = getattr(probe, "still_gives", None) is not None
        if one_answer and not self.has_call:
            raise ContractFailure("scenario", "one_answer is for a connector with still_gives")
        self.live = not self.has_call
        self.given = self.not_given = self.fetched_again = 0
        self._before: dict[str, ItemRef] = {}
        self._kept: Connector | None = None
        self._second: dict[str, str] = {}  # id -> the revision the second fetch gave
        self._either: frozenset[str] = frozenset()  # of the last step

    def _live_refs(self) -> dict[str, ItemRef]:
        return {
            key: ref
            for key, ref in self.checks.ref_of.items()
            if self.checks.last_kind[key] != "deleted"
        }

    async def before_step(self) -> None:
        self._before = self._live_refs()
        self._second = {}
        if self.live and self._before:
            self._kept = self.make()
            for ref in self._before.values():
                await self._fetched(self._kept, ref)

    async def after_apply(self) -> None:
        """The same instance asks again, before anything else is called."""
        if self._kept is None:
            return
        for external_id, ref in self._before.items():
            revision = await self._fetched(self._kept, ref)
            if revision is not None:
                self._second[external_id] = revision
        self._kept = None

    async def _fetched(self, connector: Connector, ref: ItemRef) -> str | None:
        """The revision ``fetch`` gave; None for an error, which is always an answer here."""
        try:
            item = await connector.fetch(self.checks.source, ref)
            revision = item.source_revision
        except Exception:
            return None
        return revision if type(revision) is str else None

    async def step(self, step: Step) -> None:
        if self.one_answer:
            await self._evidence_public(step)
        if self.has_call:
            await self._ask(step)
        elif self.live:
            self._check_live(step)

    def _changed(self) -> dict[str, ItemRef]:
        """Live items whose content the step changed, with their ref of before."""
        now = self._live_refs()
        return {
            key: old
            for key, old in self._before.items()
            if key in now and old.source_revision != now[key].source_revision
        }

    def _check_live(self, step: Step) -> None:
        for external_id, old in sorted(self._changed().items()):
            second = self._second.get(external_id)
            if second is None:  # it ended in an error: nothing was checked
                continue
            if second == old.source_revision:
                raise ContractFailure(
                    LIVE,
                    f"step {step.name!r}: a second fetch of {self.checks.label(external_id)} "
                    "gave the revision of before",
                )
            self.fetched_again += 1

    async def _ask(self, step: Step) -> None:
        refs = {
            key: ref
            for key, ref in self.checks.ref_of.items()
            if ref.path is not None and ref.source_revision is not None
        }
        if not refs:
            return
        either = self._either = step.denied | step.failing
        live = {key for key in refs if self.checks.last_kind[key] != "deleted"}
        ordered = tuple(refs[key] for key in sorted(refs))
        half = len(ordered) // 2
        for order in (ordered, ordered[::-1], ordered[half:] + ordered[:half]):
            await self._compare(order, live, either)
        self.given += len(live - either)
        self.not_given += 0 if self.one_answer else len(set(refs) - live)
        changed = self._changed()
        if changed:
            old = {
                key: ItemRef(key, refs[key].path, changed[key].source_revision) for key in changed
            }
            mixed = tuple(old.get(ref.external_id, ref) for ref in ordered)
            await self._compare(mixed, live - set(changed), either)
            self.not_given += 0 if self.one_answer else len(changed)

    async def _compare(
        self, refs: tuple[ItemRef, ...], live: set[str], either: frozenset[str]
    ) -> None:
        """Ask ``refs`` (in calls of at most ``MAX_STILL_GIVES``) and check the answer: ``live``
        is what must be given, unless the step lets it be either way."""
        connector = self.make()
        for start in range(0, len(refs), MAX_STILL_GIVES):
            part = refs[start : start + MAX_STILL_GIVES]
            asked = {ref.external_id for ref in part}
            answer = await self._asked(connector, part)
            if self.one_answer:
                must, must_not = asked, set[str]()
            else:
                must, must_not = (asked & live) - either, asked - live
            rule = ONE if self.one_answer else STILL
            if missing := sorted(must - answer):
                raise ContractFailure(rule, f"{self.checks.label(missing[0])} is not given")
            if wrong := sorted(must_not & answer):
                raise ContractFailure(
                    rule, f"{self.checks.label(wrong[0])} is given, deleted or as it was before"
                )

    async def _elsewhere(self) -> None:
        """Every live item at another path than its own is not given."""
        moved = tuple(
            ItemRef(key, f"{ref.path}-elsewhere", ref.source_revision)
            for key, ref in sorted(self._live_refs().items())
            if ref.path is not None and ref.source_revision is not None and key not in self._either
        )
        connector = self.make()
        for start in range(0, len(moved), MAX_STILL_GIVES):
            answer = await self._asked(connector, moved[start : start + MAX_STILL_GIVES])
            if wrong := sorted(answer):
                raise ContractFailure(
                    STILL, f"{self.checks.label(wrong[0])} is given at another path than its own"
                )

    async def _asked(self, connector: Connector, refs: tuple[ItemRef, ...]) -> frozenset[str]:
        rule = ONE if self.one_answer else STILL
        answer: object = None
        with suppress(Exception):  # raised below, outside it: no context
            answer = await cast(StillGives, connector).still_gives(self.checks.source, refs)
        if type(answer) is not frozenset or any(type(member) is not str for member in answer):
            raise ContractFailure(VALUE_TYPE, "still_gives did not give a frozenset of str")
        if answer - {ref.external_id for ref in refs}:
            raise ContractFailure(rule, "still_gives names an item that was not asked for")
        return answer

    async def _evidence_public(self, step: Step) -> None:
        """Every evidence that is given for any item reported so far names exactly ``public``."""
        connector = self.make()
        for external_id, ref in sorted(self.checks.ref_of.items()):
            try:
                evidence: PermissionEvidence = await connector.permissions(self.checks.source, ref)
            except Exception:
                continue  # an item without evidence is no breach
            self.check_public(evidence, external_id)

    def check_public(self, evidence: object, external_id: str) -> None:
        label = self.checks.label(external_id)
        if check_evidence(evidence, label, self.checks.namespaces, None, denied=False) != _PUBLIC:
            raise ContractFailure(ONE, f"evidence of {label} does not name exactly public")

    async def end(self, switch: LimitSwitch | None) -> None:
        """Another path is not given. The scenario's rate limit: the call raises it, and answers as
        before without it."""
        if self.has_call and not self.one_answer:
            await self._elsewhere()
        if not self.has_call or switch is None:
            return
        refs = tuple(
            ref
            for _, ref in sorted(self._live_refs().items())
            if ref.path is not None and ref.source_revision is not None
        )[:MAX_STILL_GIVES]
        if not refs:
            return
        connector = self.make()
        before = await self._asked(connector, refs)
        await maybe_await(switch.on())
        limited = False
        try:
            await cast(StillGives, connector).still_gives(self.checks.source, refs)
        except RateLimited:
            limited = True
        except Exception:
            pass  # raised below
        finally:
            await maybe_await(switch.off())
        if not limited:
            raise ContractFailure(STILL, "still_gives did not raise RateLimited while limited")
        if await self._asked(connector, refs) != before:
            raise ContractFailure(STILL, "still_gives answers otherwise once the limit is off")
