"""The sweep phase of a pass: deletions (``docs/work/M04-8.md`` decision 3, criterion 2), and what
an incomplete walk missed (``docs/work/M04-24.md`` decisions 1 to 3).

After the walk, the pass pages through the source's live known items (``source.known.live_after``,
in code-point order of the external id, the cursor being the last id checked) and looks each known
path up through the backend's contained ``stat_path``. The item is reported ``deleted``, under the
key ``key_calc.deletion_key`` (chained to the view's ``change_key``), when:

- its id is not one this connector writes, or its path is one ``fetching.raw_names`` refuses;
- the path is gone, leads through a directory that is gone, is not one or may not be searched
  (``Vanished``, ``Unreadable``), or a name on it fails containment;
- the entry there has another file id or lies on another volume;
- the item's known revision is not a ``meta:`` marker (it was ingested as a file) and the entry
  is no longer a regular file with one link (a directory, a symbolic link, a FIFO, a second hard
  link). An item with a ``meta:`` revision is one ``discover`` listed ``skipped`` (or a file the
  platform cannot read in full); it stays while its id is at its path, whatever its kind, so
  reconcile and the sweep agree.

When the walk of the pass was incomplete (``PassState.incomplete``) the sweep cannot tell which
items it visited, so it trusts none of those it would keep (:class:`Again`):

- each directory from the first segment down to the item's parent is listed (once per page); below
  one that is too large, unreadable or gone the item is ``deleted``;
- any other is read as if the walk had visited it at its known path, and reported ``changed`` when
  its state differs from the view's, or when the catalog holds a grant other than what is read now
  (``kind_policy``, ``docs/work/M04-26.md``). When its state cannot be read it is reported
  ``changed`` with the state ``unread``, even when that is the view's state: the engine may have
  read known evidence for the earlier report, so it must read it again.

The known items are taken in groups of at most ``groups.SIZE`` (``docs/work/M04-25.md``): what a
group reports counts only once the backend has confirmed the directories it was decided from,
those above the files an incomplete pass reads again included (``docs/work/M12-71.md``).

Every walk page was committed before the sweep starts, so a file the walk saw at a new path already
carries it in the view and is not swept; a file moved after the walk passed its new directory is
reported ``deleted`` here and ``added`` by the next pass (fail closed). Any other backend error
fails the call (``ListingFailed``). A page ends after ``page_size`` changes, the visit budget or
the hash budget (an incomplete pass only); before a page with deletions is returned the root is
checked again (``root_guard``), so a root emptied during the page fails the call instead.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.connectors.files import (
    fetching,
    groups,
    key_calc,
    kind_policy,
    root_guard,
    scan_calc,
    walk_phase,
)
from brain.connectors.files.backend import (
    BackendFailure,
    Entry,
    ShareBackend,
    TooLarge,
    Unreadable,
    Vanished,
)
from brain.connectors.files.config_policy import ShareConfig
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.page import Page
from brain.connectors.files.walk import Visit
from brain.core.connector_api import (
    MAX_KNOWN_PAGE,
    Change,
    InvalidValue,
    ItemRef,
    KnownItem,
    KnownItems,
)


def _names(item: KnownItem) -> tuple[tuple[str, ...], tuple[str, ...], int] | None:
    """(escaped segments, raw names, file id), or ``None`` for an item it never wrote."""
    try:
        parsed = fetching.raw_names(ItemRef(item.external_id, item.path))
    except InvalidValue:
        parsed = None
    return parsed


async def _present(backend: ShareBackend, item: KnownItem) -> Visit | None:
    """The known item as the walk would visit it at its known path, or ``None`` when it is no longer
    there (see the module docstring)."""
    target = _names(item)
    if target is None:
        return None
    segments, names, file_id = target
    failed = False
    try:
        entry = await backend.stat_path(names)
    except (Vanished, Unreadable):
        return None
    except BackendFailure:
        failed = True
    if failed:
        raise ListingFailed
    if entry.file_id != file_id or not entry.same_volume:
        return None
    if not walk_phase.is_meta(item) and not _one_file(entry):
        return None
    return Visit(entry, names, segments, ())


def _one_file(entry: Entry) -> bool:
    return entry.kind == "file" and entry.links == 1


def unread_change(visit: Visit, item: KnownItem) -> Change:
    """``changed`` with the known revision and the state ``unread``, chained to the view's key,
    so it is new every time."""
    entry = visit.entry
    revision = item.source_revision or scan_calc.meta_revision(entry)
    state = key_calc.unread_digest(item.external_id, item.path, revision, entry.ctime_ns)
    decided: kind_policy.Decided = ("changed", item.change_key)
    return walk_phase.new_change(decided, item.external_id, state, item.path, revision, entry.name)


class Again:
    """One sweep page of an incomplete pass: the directories listed so far and the bytes hashed."""

    def __init__(
        self,
        backend: ShareBackend,
        config: ShareConfig,
        max_bytes: int,
        since: int | None,
        hash_budget: int,
        page: Page | None = None,
        listed: dict[tuple[str, ...], bool] | None = None,
    ) -> None:
        self._backend = backend
        self._config = config
        self._max_bytes = max_bytes
        self._page = Page(since) if page is None else page
        self._hash_budget = hash_budget
        self._listed: dict[tuple[str, ...], bool] = {} if listed is None else listed

    def copy(self) -> Again:
        """The same state for a group that may have to be done again."""
        config, limit = self._config, self._max_bytes
        page, listed = self._page.copy(), dict(self._listed)
        return Again(self._backend, config, limit, page.since, self._hash_budget, page, listed)

    @property
    def full(self) -> bool:
        return self._page.hashed >= self._hash_budget

    async def _lists(self, directory: tuple[str, ...]) -> bool:
        known = self._listed.get(directory)
        if known is not None:
            return known
        failed = False
        listed = True
        try:
            await self._backend.list_directory(directory)
        except (TooLarge, Unreadable, Vanished):
            listed = False
        except BackendFailure:
            failed = True
        if failed:
            raise ListingFailed
        self._listed[directory] = listed
        return listed

    async def check(self, visit: Visit, item: KnownItem) -> Change | None:
        """What to report of an item present at its known path, ``None`` when nothing."""
        for depth in range(1, len(visit.raw)):
            if not await self._lists(visit.raw[:depth]):
                return deletion(item)
        change: Change | walk_phase.Nothing
        if _one_file(visit.entry):
            change = await walk_phase.file_change(
                self._backend, self._config, self._max_bytes, self._page, visit, item
            )
        else:
            change = walk_phase.lost_change(self._page, visit, item)
        if change is walk_phase.NO_RESULT:
            return unread_change(visit, item)
        return change if isinstance(change, Change) else None


def deletion(item: KnownItem) -> Change:
    key = key_calc.deletion_key(item.external_id, item.change_key)
    return Change("deleted", item.external_id, key)


async def _checked(
    backend: ShareBackend, found: list[Change], after: str | None, ended: bool
) -> tuple[list[Change], str | None, bool]:
    deletes = any(change.kind == "deleted" for change in found)
    if deletes and not await root_guard.root_ok(backend):
        raise ListingFailed
    return found, after, ended


async def _change(backend: ShareBackend, item: KnownItem, again: Again | None) -> Change | None:
    visit = await _present(backend, item)
    if visit is None:
        return deletion(item)
    return None if again is None else await again.check(visit, item)


async def _group(
    backend: ShareBackend, items: Sequence[KnownItem], room: int, again: Again | None
) -> tuple[list[Change], int, Again | None]:
    """One group: its changes (at most ``room``), the items it checked, ``again`` after it."""

    async def attempt() -> tuple[list[Change], int, Again | None]:
        tried = None if again is None else again.copy()
        found: list[Change] = []
        checked = 0
        for item in items:
            checked += 1
            change = await _change(backend, item, tried)
            if change is not None:
                found.append(change)
            if len(found) >= room or (tried is not None and tried.full):
                break
        return found, checked, tried

    return await groups.run(backend, attempt)


async def sweep_page(
    backend: ShareBackend,
    known: KnownItems,
    after: str | None,
    page_size: int,
    budget: int,
    again: Again | None = None,
) -> tuple[list[Change], str | None, bool]:
    """(changes, the last id checked, whether the sweep ended); ``again`` for an incomplete pass."""
    found: list[Change] = []
    checked = 0
    while True:
        limit = min(MAX_KNOWN_PAGE, budget - checked)
        page = await known.live_after(after, limit)
        for start in range(0, len(page), groups.SIZE):
            items = page[start : start + groups.SIZE]
            changes, count, again = await _group(backend, items, page_size - len(found), again)
            found += changes
            checked += count
            after = items[count - 1].external_id
            hashed = again is not None and again.full
            if len(found) >= page_size or checked >= budget or hashed:
                last = start + count == len(page) and len(page) < limit
                return await _checked(backend, found, after, last)
        if len(page) < limit:
            return await _checked(backend, found, after, True)
