"""The kit's rule for a connector with ``permissions_of`` (``docs/work/M12-72.md`` decision 9).

Rule ``evidence-together``: after each step every item reported so far, a deleted one with its last
ref, is asked by itself on one connector, and then all of them together on fresh connectors, in
three orders. Each item has exactly one answer, under its own id, and it is the one it has by
itself: the same principals, or ``unknown`` for ``PermissionUnknown``, ``gone`` for ``ItemGone``
and ``failed`` for any other error. The times are not compared, only checked. So an item with
unknown evidence, or a deleted one, changes no other.

With the scenario's rate limit on, the call raises ``RateLimited``, or it gives the limit beside
the answers it has, at least one, each as before the limit; an item it did not reach has none. With
the limit off, the same connector answers for every item again.

A scenario must have a step with two items of different principals and one without evidence, all
asked together: otherwise a connector that mixes its answers up would pass (rule ``scenario``). A
connector without the call is not asked, and nothing of this holds for it.

Messages name an item only as ``Checks.label`` does, and never a principal.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, cast

from brain.core.connector_api import (
    EVIDENCE_OUTCOMES,
    MAX_EVIDENCE_GROUP,
    Connector,
    EvidenceAnswer,
    EvidenceBatch,
    GroupEvidence,
    ItemGone,
    ItemRef,
    PermissionUnknown,
    RateLimited,
)
from brain.testing.connector_contract_checks import Checks
from brain.testing.connector_contract_evidence import check_evidence
from brain.testing.connector_contract_failure import VALUE_TYPE, ContractFailure, read
from brain.testing.connector_contract_limit import LimitSwitch, maybe_await

if TYPE_CHECKING:
    from brain.testing.connector_contract import Step

__all__ = ["GroupRule"]

RULE = "evidence-together"
_BARE = object()  # the call raised ``RateLimited`` while the source was limited
Outcome = frozenset[str] | str  # the principals, or one of ``EVIDENCE_OUTCOMES``


class GroupRule:
    """The rule over one run. ``answers`` counts the answers compared."""

    def __init__(self, checks: Checks, make_connector: Callable[[], Connector]) -> None:
        self.checks = checks
        self.make = make_connector
        self.applies = getattr(make_connector(), "permissions_of", None) is not None
        self.answers = 0
        self.telling = False  # a step showed two different sets and an item without evidence

    async def step(self, step: Step) -> None:
        """All items together, after ``step`` was read and checked."""
        refs = self._refs()
        if not self.applies or not refs:
            return
        alone = await self._alone(refs, step.denied)
        held = {value for value in alone.values() if not isinstance(value, str)}
        self.telling |= len(held) > 1 and any(isinstance(v, str) for v in alone.values())
        half = len(refs) // 2
        for order in (refs, refs[::-1], refs[half:] + refs[:half]):
            batch = await self._asked(self.make(), order)
            self._compare(batch, alone, step.denied, limited=False)

    async def end(self, switch: LimitSwitch | None, step: Step) -> None:
        """After the last step: whether the scenario could tell, and the rate limit."""
        if not self.applies:
            return
        if not self.telling:
            raise ContractFailure(
                "scenario",
                "a connector with permissions_of needs a step with two items of different "
                "principals and one without evidence",
            )
        if switch is None:
            return
        refs, connector = self._refs(), self.make()
        alone = await self._alone(refs, step.denied)
        await maybe_await(switch.on())
        try:
            batch = await self._asked(connector, refs, limited=True)
        finally:
            await maybe_await(switch.off())
        if batch is not _BARE:
            self._compare(batch, alone, step.denied, limited=True)
        batch = await self._asked(connector, refs)
        self._compare(batch, alone, step.denied, limited=False)

    def _refs(self) -> tuple[ItemRef, ...]:
        known = sorted(self.checks.ref_of.items())
        return tuple(ref for _, ref in known[:MAX_EVIDENCE_GROUP])

    async def _alone(self, refs: tuple[ItemRef, ...], denied: frozenset[str]) -> dict[str, Outcome]:
        """What ``permissions`` gives for each item."""
        connector = self.make()
        found: dict[str, Outcome] = {}
        for ref in refs:
            try:
                evidence = await connector.permissions(self.checks.source, ref)
            except PermissionUnknown:
                found[ref.external_id] = "unknown"
            except ItemGone:
                found[ref.external_id] = "gone"
            except Exception:
                found[ref.external_id] = "failed"
            else:
                found[ref.external_id] = self._principals(evidence, ref.external_id, denied)
        return found

    def _principals(self, evidence: object, item: str, denied: frozenset[str]) -> frozenset[str]:
        label = self.checks.label(item)
        return check_evidence(evidence, label, self.checks.namespaces, None, denied=item in denied)

    async def _asked(
        self, connector: Connector, refs: tuple[ItemRef, ...], *, limited: bool = False
    ) -> object:
        """What the call gave; ``_BARE`` for a ``RateLimited`` while the source is limited."""
        try:
            return await cast(GroupEvidence, connector).permissions_of(self.checks.source, refs)
        except RateLimited:
            if limited:
                return _BARE
        except Exception:
            pass  # raised below, outside this block
        other = " other than RateLimited while the source was limited" if limited else ""
        raise ContractFailure(RULE, f"permissions_of raised an exception{other}")

    def _compare(
        self,
        batch: object,
        alone: Mapping[str, Outcome],
        denied: frozenset[str],
        *,
        limited: bool,
    ) -> None:
        if type(batch) is not EvidenceBatch:
            raise ContractFailure(RULE, "permissions_of gave no EvidenceBatch")
        limit = read(batch, "limit", "the limit of a batch")
        if (limit is not None) is not limited:
            what = "without the limit" if limited else "with a limit that is not there"
            raise ContractFailure(RULE, f"permissions_of gave a batch {what}")
        if limited and not issubclass(type(limit), RateLimited):
            raise ContractFailure(VALUE_TYPE, "the limit of a batch is not a RateLimited")
        given = read(batch, "answers", "the answers of a batch")
        if type(given) is not tuple:
            raise ContractFailure(VALUE_TYPE, "the answers of a batch are not exactly a tuple")
        seen: set[str] = set()
        for answer in given:
            item = self._item(answer)
            if item not in alone:
                raise ContractFailure(RULE, "an answer names an item that was not asked for")
            if item in seen:
                raise ContractFailure(RULE, f"{self.checks.label(item)} has two answers")
            seen.add(item)
            if self._outcome(answer, item, denied) != alone[item]:
                raise ContractFailure(
                    RULE, f"{self.checks.label(item)} has another answer than by itself"
                )
        if limited and not seen:
            raise ContractFailure(RULE, "a limit without an answer must be raised")
        if not limited and (missing := sorted(set(alone) - seen)):
            raise ContractFailure(RULE, f"{self.checks.label(missing[0])} has no answer")
        self.answers += len(seen)

    def _item(self, answer: object) -> str:
        if type(answer) is not EvidenceAnswer:
            raise ContractFailure(VALUE_TYPE, "an answer of a batch is not an EvidenceAnswer")
        item = read(answer, "external_id", "the id of an answer")
        if type(item) is not str:
            raise ContractFailure(VALUE_TYPE, "the id of an answer is not exactly a str")
        return item

    def _outcome(self, answer: object, item: str, denied: frozenset[str]) -> Outcome:
        label = self.checks.label(item)
        evidence = read(answer, "evidence", f"the evidence of {label}")
        outcome = read(answer, "outcome", f"the outcome of {label}")
        if evidence is None and type(outcome) is str and outcome in EVIDENCE_OUTCOMES:
            return outcome
        if evidence is None or outcome is not None:
            raise ContractFailure(RULE, f"{label} has not exactly one of evidence and an outcome")
        return self._principals(evidence, item, denied)
