"""The sweep phase of a pass: deletions (``docs/work/M04-8.md`` decision 3, criterion 2).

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

Every walk page was committed before the sweep starts, so a file the walk saw at a new path already
carries it in the view and is not swept; a file moved after the walk passed its new directory is
reported ``deleted`` here and ``added`` by the next pass (fail closed). Any other backend error
fails the call (``ListingFailed``). A page ends after ``page_size`` deletions or the visit budget;
before a page with deletions is returned the root is checked again (``root_guard``), so a root
emptied during the page fails the call instead.
"""

from __future__ import annotations

from brain.connectors.files import fetching, key_calc, root_guard, scan_calc
from brain.connectors.files.backend import BackendFailure, ShareBackend, Unreadable, Vanished
from brain.connectors.files.errors import ListingFailed
from brain.core.connector_api import (
    MAX_KNOWN_PAGE,
    Change,
    InvalidValue,
    ItemRef,
    KnownItem,
    KnownItems,
)


def _names(item: KnownItem) -> tuple[tuple[str, ...], int] | None:
    try:
        parsed = fetching.raw_names(ItemRef(item.external_id, item.path))
    except InvalidValue:
        parsed = None
    if parsed is None:
        return None
    _, names, file_id = parsed
    return names, file_id


async def present(backend: ShareBackend, item: KnownItem) -> bool:
    """Whether the known item is still at its known path (see the module docstring)."""
    target = _names(item)
    if target is None:
        return False
    names, file_id = target
    failed = False
    try:
        entry = await backend.stat_path(names)
    except (Vanished, Unreadable):
        return False
    except BackendFailure:
        failed = True
    if failed:
        raise ListingFailed
    if entry.file_id != file_id or not entry.same_volume:
        return False
    revision = item.source_revision
    if revision is not None and revision.startswith(scan_calc.META_PREFIX):
        return True
    return entry.kind == "file" and entry.links == 1


def deletion(item: KnownItem) -> Change:
    key = key_calc.deletion_key(item.external_id, item.change_key)
    return Change("deleted", item.external_id, key)


async def _checked(
    backend: ShareBackend, found: list[Change], after: str | None, ended: bool
) -> tuple[list[Change], str | None, bool]:
    if found and not await root_guard.root_ok(backend):
        raise ListingFailed
    return found, after, ended


async def sweep_page(
    backend: ShareBackend, known: KnownItems, after: str | None, page_size: int, budget: int
) -> tuple[list[Change], str | None, bool]:
    """(deletions, the last id checked, whether the sweep ended)."""
    found: list[Change] = []
    checked = 0
    while True:
        limit = min(MAX_KNOWN_PAGE, budget - checked)
        page = await known.live_after(after, limit)
        for index, item in enumerate(page):
            checked += 1
            after = item.external_id
            if not await present(backend, item):
                found.append(deletion(item))
            if len(found) >= page_size or checked >= budget:
                last = index == len(page) - 1 and len(page) < limit
                return await _checked(backend, found, after, last)
        if len(page) < limit:
            return await _checked(backend, found, after, True)
