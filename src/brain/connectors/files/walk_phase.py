"""The walk phase of a pass: kinds and keys (``docs/work/M04-8.md`` decisions 2 and 4, criteria
1, 3 and 4).

The walk is M04-6's (order, cursor, bounds, listing errors). Visits are taken in chunks of at most
:data:`LOOKUP_CHUNK` and the ids of their files looked up in the source's known items at once
(``source.known.lookup``; within ``MAX_KNOWN_LOOKUP``). For every regular file on the root's volume
with one link (a file with more is not an item: the sweep removes a known one):

1. revision: the ``meta:`` marker when its link does not fit; else, when ``scan_calc.needs_hash``,
   the file is read (``scan.assess``; one that changes while read is left to the next pass); else
   the known item's ``sha256:`` revision;
2. evidence, read on every pass whatever the file's times (``evidence_read``; unknown without a
   ``principal_host``); a file gone from that path meanwhile is left to the next pass;
3. ``<state>`` (``key_calc.state_digest``) and the kind: an id already reported earlier in this
   page is reported again (``changed``, or ``renamed`` at another path) whatever the view says,
   since the view does not yet hold this page; an unknown or deleted known item is ``added``; a
   live one is not reported when its ``change_key`` is exactly in the ``fs2`` form and carries this
   ``<state>``, else it is ``changed`` at its known path and ``renamed`` at another;
4. key ``fs2:<state>:<link>``, chained to the key reported earlier in the page or else the view's.

A page ends after ``page_size`` changes, ``VISIT_BUDGET`` visits or ``HASH_BUDGET`` bytes hashed,
with the cursor at its last visit, and always where the walk ends.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Literal

from brain.connectors.files import (
    evidence_read,
    key_calc,
    links_policy,
    names_policy,
    scan_calc,
)
from brain.connectors.files.backend import ShareBackend
from brain.connectors.files.config_policy import ShareConfig
from brain.connectors.files.listing import COLLECTION_ID
from brain.connectors.files.scan import assess
from brain.connectors.files.walk import Visit, WalkStats, walk
from brain.core.connector_api import Change, KnownItem, KnownItems

LOOKUP_CHUNK = 250
Kind = Literal["added", "changed", "renamed"]


@dataclass(frozen=True)
class Budget:
    page_size: int
    visits: int
    hashed: int


@dataclass
class Page:
    """What one call of the walk phase found so far."""

    since: int | None
    found: list[Change] = field(default_factory=list)
    reported: dict[str, Change] = field(default_factory=dict)  # this page's last change per id
    visited: int = 0
    hashed: int = 0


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
    page: Page, item_id: str, path: str, state: str, known: KnownItem | None
) -> tuple[Kind, str | None] | None:
    """(kind, the key the new key is chained to), or ``None`` when the file is unchanged."""
    earlier = page.reported.get(item_id)
    if earlier is not None:
        return ("changed" if earlier.path == path else "renamed"), earlier.change_key
    if known is None or known.deleted:
        return "added", None if known is None else known.change_key
    if key_calc.state_of(known.change_key) == state:
        return None
    return ("changed" if known.path == path else "renamed"), known.change_key


async def file_change(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    page: Page,
    visit: Visit,
    known: KnownItem | None,
) -> Change | None:
    item_id = _item(visit)
    path = names_policy.join(visit.segments)
    if item_id is None or path is None:
        return None
    revised = await _revision(backend, config, max_bytes, page, visit, known)
    if revised is None:
        return None  # changed while read: the next pass reports it
    revision, ctime_ns = revised
    read = evidence_read.UNKNOWN
    if config.principal_host is not None:
        read = await evidence_read.read(
            backend, config.principal_host, visit.raw, visit.entry.file_id
        )
    if read.vanished:
        return None  # gone from this path meanwhile: the next pass or the sweep sees it
    state = key_calc.state_digest(item_id, path, revision, ctime_ns, read.principals)
    decided = _kind(page, item_id, path, state, known)
    if decided is None:
        return None
    kind, previous = decided
    key = key_calc.change_key(state, previous)
    title = names_policy.title(visit.entry.name)
    return Change(kind, item_id, key, path, revision, title, COLLECTION_ID)


async def _chunk(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    known: KnownItems,
    page: Page,
    visits: list[Visit],
    budget: Budget,
) -> tuple[str, ...] | None:
    """Handle ``visits`` in order; the cursor to resume after when the page is full, else None."""
    ids = [item_id for item_id in map(_item, visits) if item_id is not None]
    found: Mapping[str, KnownItem] = await known.lookup(ids) if ids else {}
    for visit in visits:
        page.visited += 1
        item_id = _item(visit)
        if item_id is not None:
            change = await file_change(backend, config, max_bytes, page, visit, found.get(item_id))
            if change is not None:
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
    pending: list[Visit] = []
    async with aclosing(walk(backend, cursor, WalkStats())) as visits:
        async for visit in visits:
            pending.append(visit)
            if len(pending) >= LOOKUP_CHUNK:
                stop = await _chunk(backend, config, max_bytes, known, page, pending, budget)
                if stop is not None:
                    return stop
                pending = []
    return await _chunk(backend, config, max_bytes, known, page, pending, budget)
