"""The walk phase of a pass: kinds and keys (``docs/work/M04-8.md`` decisions 2 and 4, criteria
1, 3 and 4).

The walk is M04-6's (order, cursor, bounds, listing errors). Visits are taken in chunks of at most
:data:`LOOKUP_CHUNK` and the ids of their files looked up in the source's known items at once
(``source.known.lookup``; within ``MAX_KNOWN_LOOKUP``). A chunk is one group (``groups``,
``docs/work/M04-25.md``): it works on a copy of the page, which counts only when the group is
confirmed. For every regular file on the root's volume with one link (a file with more is not an
item: the sweep removes a known one):

1. revision: the ``meta:`` marker when its link does not fit; else, when ``scan_calc.needs_hash``,
   the file is read (``scan.assess``; one that changes while read is left to the next pass); else
   the known item's ``sha256:`` revision;
2. evidence, read on every pass whatever the file's times (``evidence_read``; unknown without a
   ``principal_host``); a file gone from that path meanwhile is left to the next pass;
3. ``<state>`` (``key_calc.state_digest``) and the kind: an id already reported earlier in this
   page is reported again (``changed``, or ``renamed`` at another path) whatever the view says,
   since the view does not yet hold this page; an unknown or deleted known item is ``added``; a
   live one is not reported when its ``change_key`` is exactly in the ``fs2`` form and carries this
   ``<state>``, else it is ``changed`` at its known path and ``renamed`` at another. A file whose
   access read ended in a backend error has the state ``unread`` and is reported even when the view
   holds that state: the engine may have read evidence for the earlier report that is now out of
   date (``docs/work/M04-24.md``, amendment);
4. key ``fs2:<state>:<link>``, chained to the key reported earlier in the page or else the view's.

A page ends after ``page_size`` changes, ``VISIT_BUDGET`` visits or ``HASH_BUDGET`` bytes hashed,
with the cursor at its last visit, and always where the walk ends.

``docs/work/M04-24.md``: ``Page.incomplete`` (decision 2) is set when the walk noticed a gap
(``WalkStats.incomplete``) or when a visited entry whose id is a live known item gave no result
(:data:`NO_RESULT`: changed while read, gone when its access was read; or a ``sha256:`` item whose
entry is not one regular file on the root's volume). The sweep then reads again what it keeps. A
known ``meta:`` item whose entry at its known path is no longer such a file is reported ``changed``
with unknown evidence (:func:`lost_change`, decision 4).
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import aclosing
from enum import Enum
from typing import Final, Literal

from brain.connectors.files import (
    evidence_read,
    groups,
    key_calc,
    links_policy,
    names_policy,
    scan_calc,
)
from brain.connectors.files.backend import ShareBackend
from brain.connectors.files.config_policy import ShareConfig
from brain.connectors.files.listing import COLLECTION_ID
from brain.connectors.files.page import Budget, Page
from brain.connectors.files.scan import assess
from brain.connectors.files.walk import Visit, WalkStats, walk
from brain.core.connector_api import Change, KnownItem, KnownItems

LOOKUP_CHUNK = groups.SIZE
Kind = Literal["added", "changed", "renamed"]


class Nothing(Enum):
    """Why a visited file gives no change."""

    UNCHANGED = "unchanged"
    NO_RESULT = "no result"  # its state could not be read


UNCHANGED: Final = Nothing.UNCHANGED
NO_RESULT: Final = Nothing.NO_RESULT


def is_meta(known: KnownItem) -> bool:
    """Whether the item's revision is a ``meta:`` marker (not a file read in full)."""
    revision = known.source_revision
    return revision is not None and revision.startswith(scan_calc.META_PREFIX)


def _item(visit: Visit) -> str | None:
    entry = visit.entry
    if entry.kind != "file" or not entry.same_volume or entry.links != 1:
        return None
    return scan_calc.external_id(entry.file_id)


async def _revision(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    page: Page,
    visit: Visit,
    known: KnownItem | None,
) -> tuple[str, int] | None:
    """(revision, ``ctime_ns``) of the file, or ``None`` when it changed while it was read."""
    entry = visit.entry
    if links_policy.link(config.base_url, visit.segments) is None:
        return scan_calc.meta_revision(entry), entry.ctime_ns
    revision = None if known is None else known.source_revision
    if revision is not None and not scan_calc.needs_hash(page.since, entry, known):
        return revision, entry.ctime_ns
    assessed = await assess(backend, visit, max_bytes)
    if assessed is None:
        return None
    page.hashed += assessed.hashed
    return assessed.revision, assessed.ctime_ns


def _kind(
    page: Page, item_id: str, path: str, state: str, known: KnownItem | None, unread: bool = False
) -> tuple[Kind, str | None] | None:
    """(kind, the key the new key is chained to), or ``None`` when the file is unchanged."""
    earlier = page.reported.get(item_id)
    if earlier is not None:
        return ("changed" if earlier.path == path else "renamed"), earlier.change_key
    if known is None or known.deleted:
        return "added", None if known is None else known.change_key
    if not unread and key_calc.state_of(known.change_key) == state:
        return None
    return ("changed" if known.path == path else "renamed"), known.change_key


async def file_change(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    page: Page,
    visit: Visit,
    known: KnownItem | None,
) -> Change | Nothing:
    item_id = _item(visit)
    path = names_policy.join(visit.segments)
    if item_id is None or path is None:
        return NO_RESULT
    revised = await _revision(backend, config, max_bytes, page, visit, known)
    if revised is None:
        return NO_RESULT  # changed while read: the sweep or the next pass reports it
    revision, ctime_ns = revised
    read = evidence_read.UNKNOWN
    if config.principal_host is not None:
        read = await evidence_read.read(backend, config, visit.raw, visit.entry.file_id)
    if read.vanished:
        return NO_RESULT  # gone from this path meanwhile: the sweep or the next pass sees it
    if read.failed:
        state = key_calc.unread_digest(item_id, path, revision, ctime_ns)
    else:
        state = key_calc.state_digest(item_id, path, revision, ctime_ns, read.principals)
    decided = _kind(page, item_id, path, state, known, read.failed)
    if decided is None:
        return UNCHANGED
    return new_change(decided, item_id, state, path, revision, visit.entry.name)


def new_change(
    decided: tuple[Kind, str | None], item_id: str, state: str, path: str, revision: str, name: str
) -> Change:
    kind, previous = decided
    key = key_calc.change_key(state, previous)
    return Change(kind, item_id, key, path, revision, names_policy.title(name), COLLECTION_ID)


def lost_change(page: Page, visit: Visit, known: KnownItem) -> Change | Nothing:
    """The live ``meta:`` item whose entry at its known path is on the root's volume but no longer
    a regular file with one link (``docs/work/M04-24.md`` decision 4): its state now has unknown
    evidence. No access read is made; the backend would refuse it."""
    entry = visit.entry
    path = names_policy.join(visit.segments)
    if path is None or path != known.path or not entry.same_volume:
        return UNCHANGED
    revision = scan_calc.meta_revision(entry)
    state = key_calc.state_digest(known.external_id, path, revision, entry.ctime_ns, None)
    decided = _kind(page, known.external_id, path, state, known)
    if decided is None:
        return UNCHANGED
    return new_change(decided, known.external_id, state, path, revision, entry.name)


async def _visited(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    page: Page,
    visit: Visit,
    known: KnownItem | None,
) -> Change | Nothing:
    """The change of one visited entry; sets ``page.incomplete`` for a live item without one."""
    item_id = scan_calc.external_id(visit.entry.file_id)
    live = known is not None and not known.deleted
    if _item(visit) is not None:
        change = await file_change(backend, config, max_bytes, page, visit, known)
        if change is NO_RESULT and (live or item_id in page.reported):
            page.incomplete = True
        return change
    if known is None or not live:
        return UNCHANGED  # not an item: the sweep removes one reported earlier in this page
    if not is_meta(known):
        page.incomplete = True
        return NO_RESULT
    return lost_change(page, visit, known)


async def _chunk(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    known: KnownItems,
    page: Page,
    visits: list[Visit],
    budget: Budget,
) -> tuple[str, ...] | None:
    """Handle ``visits`` as one group; the cursor to resume after when the page is full."""
    ids = [scan_calc.external_id(visit.entry.file_id) for visit in visits]
    found: Mapping[str, KnownItem] = await known.lookup(ids) if ids else {}

    async def attempt() -> tuple[Page, tuple[str, ...] | None]:
        tried = page.copy()
        return tried, await _handled(backend, config, max_bytes, found, tried, visits, budget)

    tried, stop = await groups.run(backend, attempt)
    page.take(tried)
    return stop


async def _handled(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    found: Mapping[str, KnownItem],
    page: Page,
    visits: list[Visit],
    budget: Budget,
) -> tuple[str, ...] | None:
    """Handle ``visits`` in order into ``page``; the cursor when it is full, else None."""
    for visit in visits:
        page.visited += 1
        item_id = scan_calc.external_id(visit.entry.file_id)
        change = await _visited(backend, config, max_bytes, page, visit, found.get(item_id))
        if isinstance(change, Change):
            page.found.append(change)
            page.reported[item_id] = change
        if (
            len(page.found) >= budget.page_size
            or page.visited >= budget.visits
            or page.hashed >= budget.hashed
        ):
            return visit.segments
    return None


async def walk_page(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    known: KnownItems,
    page: Page,
    cursor: tuple[str, ...],
    budget: Budget,
) -> tuple[str, ...] | None:
    """Walk from ``cursor`` into ``page``: the cursor to resume after, or None at the walk's end."""
    stats = WalkStats()
    stop = await _walk(backend, config, max_bytes, known, page, cursor, budget, stats)
    page.incomplete = page.incomplete or stats.incomplete
    return stop


async def _walk(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    known: KnownItems,
    page: Page,
    cursor: tuple[str, ...],
    budget: Budget,
    stats: WalkStats,
) -> tuple[str, ...] | None:
    pending: list[Visit] = []
    async with aclosing(walk(backend, cursor, stats)) as visits:
        async for visit in visits:
            pending.append(visit)
            if len(pending) >= LOOKUP_CHUNK:
                stop = await _chunk(backend, config, max_bytes, known, page, pending, budget)
                if stop is not None:
                    return stop
                pending = []
    return await _chunk(backend, config, max_bytes, known, page, pending, budget)
