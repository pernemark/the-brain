"""The kit's rules for the name of an item (``docs/work/M12-117.md`` decisions 7 and 8).

* ``too-large-seen``: after each step, every live item the step lists in ``too_large`` is fetched.
  A connector without ``still_gives`` says in ``ItemTooLarge.seen`` under which name it read the
  item, unless the step lists the id in ``too_large_unread`` (refused before its metadata); one
  with the call may leave it out. What is said is checked: exactly the contract's types, the id
  asked for, the path and revision last reported, and the title and link the source gave for them.
  The item is also asked for with a ref of an older path and revision, which the connector need not
  answer; a name it says then is the item's all the same, never the ref's.
* ``ref-names``, a connector with the call (not one of ``one_answer``): at one path and one revision
  an item has one title and one link, in every change, listing, ``fetch`` and refused size of all
  steps; one that gives no title or no link says nothing. Of a link, ``link_without_version`` takes
  out the part that names a fixed version at the source, which may differ and must not hold the
  title. Where a title seen is not the one ``title_of_path`` takes from its path, a step lists in
  ``retitled`` the items whose title alone it changes, and each then has another title at its path.
  After each step the kit lists the source and fetches every live item.

Messages name an item only as ``Checks.label`` does, and never a title, a path or a link.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import unquote

from brain.core import text_policy
from brain.core.connector_api import (
    MAX_KEY_BYTES,
    MAX_PATH_BYTES,
    MAX_TITLE_BYTES,
    MAX_URL_BYTES,
    Change,
    Connector,
    ItemRef,
    ItemTooLarge,
    SeenItem,
)
from brain.core.connector_text import refused
from brain.testing.connector_contract_checks import Checks
from brain.testing.connector_contract_failure import VALUE_TYPE, ContractFailure

if TYPE_CHECKING:
    from brain.testing.connector_contract_scenario import Scenario, Step

__all__ = ["NameRules"]

SEEN = "too-large-seen"
NAMES = "ref-names"
_FIELDS = ("external_id", "path", "source_revision", "title", "canonical_url")


@dataclass
class _Name:
    title: str | None = None
    link: str | None = None  # without the part that names a version


def _text(value: object, max_bytes: int) -> str | None:
    """``value`` if the core would accept it as text: one it would refuse says nothing here (the
    rule ``text-value`` is the one for it)."""
    return value if type(value) is str and text_policy.text_ok(value, max_bytes) else None


class NameRules:
    """The rules over one run: ``before_step``, ``changes`` as they are read, ``step`` once they
    were checked, ``end`` after the last."""

    def __init__(
        self, checks: Checks, make_connector: Callable[[], Connector], scenario: Scenario
    ) -> None:
        self.checks = checks
        self.make = make_connector
        self.scenario = scenario
        self.has_call = getattr(make_connector(), "still_gives", None) is not None
        self.refs = self.has_call and not scenario.one_answer
        self.names: dict[tuple[str, str, str], _Name] = {}
        self.titles: dict[str, str] = {}  # id -> the title of its last change that gave one
        self.latest: dict[str, tuple[str, str]] = {}  # id -> (path, title) last seen
        self._before: dict[str, tuple[str, str]] = {}
        self._own_title = False  # a title was seen that is not the one its path gives

    def before_step(self) -> None:
        self._before = dict(self.latest)

    def changes(self, changes: Sequence[Change]) -> None:
        for change in changes:
            if change.kind == "deleted":
                continue
            if change.title is not None:
                self.titles[change.external_id] = change.title
            self._note(change.external_id, change.path, change.source_revision, change.title, None)

    def _note(
        self, external_id: str, path: object, revision: object, title: object, link: object
    ) -> None:
        """One entry of the connector's: checked against every earlier one of its name."""
        path, revision = _text(path, MAX_PATH_BYTES), _text(revision, MAX_KEY_BYTES)
        title, link = _text(title, MAX_TITLE_BYTES), _text(link, MAX_URL_BYTES)
        if path is None or revision is None:
            return
        cut = None if link is None else self._cut(external_id, link, title)
        known = self.names.setdefault((external_id, path, revision), _Name())
        if title is not None:
            self.latest[external_id] = (path, title)
            if title != self.scenario.title_of_path(path):
                self._own_title = True
        if self.refs:
            label = self.checks.label(external_id)
            if title is not None and known.title not in (None, title):
                raise ContractFailure(NAMES, f"{label} has two titles at one path and revision")
            if cut is not None and known.link not in (None, cut):
                raise ContractFailure(NAMES, f"{label} has two links at one path and revision")
        known.title = title if title is not None else known.title
        known.link = cut if cut is not None else known.link

    def _cut(self, external_id: str, link: str, title: str | None) -> str:
        """``link`` without the part that names a version, which does not hold the title."""
        cut = self.scenario.link_without_version
        if cut is None:
            return link
        found = cut(link)
        if title and self.refs:
            wanted = title.casefold()
            if wanted in unquote(link).casefold() and wanted not in unquote(found).casefold():
                raise ContractFailure(
                    NAMES,
                    f"the part of the link of {self.checks.label(external_id)} taken as a "
                    "version holds the title",
                )
        return found

    async def step(self, step: Step) -> None:
        live = {
            key: ref
            for key, ref in sorted(self.checks.ref_of.items())
            if self.checks.last_kind[key] != "deleted"
        }
        asked = {key: ref for key, ref in live.items() if key in step.too_large}
        if self.refs or asked:
            await self._listing()
        if self.refs:
            await self._fetch_all(step, live)
        for external_id, ref in asked.items():
            await self._too_large(step, external_id, ref)
        if self.refs:
            self._retitled(step)

    async def _listing(self) -> None:
        try:
            found = await self.make().discover(self.checks.source)
            entries = [(i.ref, i.canonical_url) for i in found.items]
        except Exception:
            return  # another rule's: nothing is seen
        for ref, link in entries:
            external_id = _text(ref.external_id, MAX_KEY_BYTES)
            if external_id is not None:
                self._note(external_id, ref.path, ref.source_revision, None, link)

    async def _fetch_all(self, step: Step, live: dict[str, ItemRef]) -> None:
        connector = self.make()
        for external_id, ref in live.items():
            if external_id in step.too_large:
                continue
            try:
                item = await connector.fetch(self.checks.source, ref)
                entry = (item.path, item.source_revision, item.title, item.canonical_url)
            except Exception:
                continue  # an error says nothing of a name
            self._note(external_id, *entry)

    async def _too_large(self, step: Step, external_id: str, ref: ItemRef) -> None:
        required = not self.has_call and external_id not in step.too_large_unread
        older = ItemRef(external_id, f"{ref.path}-of-before", "revision-of-before")
        for asked, must in ((ref, required), (older, False)):
            refused_size, value = await self._refusal(asked)
            if value is not None:
                self._check_seen(external_id, ref, value)
            elif must and refused_size:
                raise ContractFailure(
                    SEEN, f"{self.checks.label(external_id)}: its size is refused without its name"
                )

    async def _refusal(self, ref: ItemRef) -> tuple[bool, object]:
        """Whether ``fetch`` raised ``ItemTooLarge``, and the name beside it."""
        try:
            await self.make().fetch(self.checks.source, ref)
        except ItemTooLarge as error:
            return True, error.seen
        except Exception:
            pass  # the rule too-large is the one for another answer
        return False, None

    def _check_seen(self, external_id: str, ref: ItemRef, value: object) -> None:
        label = self.checks.label(external_id)
        if type(value) is not SeenItem:
            raise ContractFailure(VALUE_TYPE, f"the name of {label} is not a SeenItem")
        fields = {name: getattr(value, name, None) for name in _FIELDS}
        if refused(fields, SeenItem):
            raise ContractFailure(VALUE_TYPE, f"the name of {label} holds a value that is no text")
        given = self.names.get((external_id, str(ref.path), str(ref.source_revision)), _Name())
        title = self.titles.get(external_id, given.title)
        link = self._cut(external_id, value.canonical_url, value.title)
        wrong = (
            ("external id", value.external_id != external_id),
            ("path", value.path != ref.path),
            ("revision", value.source_revision != ref.source_revision),
            ("title", title is not None and value.title != title),
            ("link", given.link is not None and link != given.link),
        )
        for field, differs in wrong:
            if differs:
                raise ContractFailure(SEEN, f"{label} is named with another {field} than it has")
        self._note(external_id, value.path, value.source_revision, value.title, value.canonical_url)

    def _retitled(self, step: Step) -> None:
        for external_id in sorted(step.retitled):
            old, new = self._before.get(external_id), self.latest.get(external_id)
            if old is None or new is None or old[0] != new[0] or old[1] == new[1]:
                raise ContractFailure(
                    NAMES,
                    f"step {step.name!r}: {self.checks.label(external_id)} has not another title "
                    "at the same path",
                )

    def end(self) -> None:
        """A source with titles of its own had a step that changes a title alone."""
        if self.refs and self._own_title and not any(s.retitled for s in self.scenario.steps):
            raise ContractFailure(NAMES, "no step of the scenario changes a title alone")
