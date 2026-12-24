"""``discover`` of the file share (``docs/work/M04-6.md`` criterion 8, decisions 2, 3 and 9).

The whole tree is walked (no budget). Directories are not items; every other entry the walk
reaches is listed, each with collection ``share``, a path and a revision:

- an eligible regular file whose link fits is ``available`` with ``sha256:`` (read in full within
  the limit) or the ``meta:`` marker (over the limit, or unreadable to the platform);
- a regular file whose link does not fit is ``skipped`` ``link_too_long``;
- every other entry is ``skipped`` with its reason code and the ``meta:`` marker, so reconcile
  re-ingests (and ``fetch`` hides) an asset whose file became a hard link or similar.

Each external id is listed once: a hard link under the first path in walk order (decision 2), and
for ids that collide across volumes an ``available`` entry wins over a ``skipped`` one.

Files are read in groups (``groups``, ``docs/work/M12-71.md`` decisions 3, 4 and 7): at most
``groups.SIZE`` visits of the walk, and files of together at most the page's hash budget by their
listed sizes (one larger file is a group of its own). A group's items join the listing only when
the group is confirmed; the walk's own listings are made between the groups. Files that grow after
their listing, or that a server lists too small, can make a group read more, at most
``groups.SIZE`` times ``max_item_bytes`` and twice when it is done again, one content held at a
time. A file can wait for its read until its group is full; one that is gone by then is left out,
as before.

Before the walk the root guard runs (``root_guard``, ``docs/work/M04-8.md`` decision 6): an empty or
untrusted root while the source's known items hold a live item fails the call, so reconcile
deletes nothing; a view that cannot answer fails it too.

The result is ``partial`` when the walk left out entries of an unknown number
(``WalkStats.partial``, ``docs/work/M12-44.md``); what is listed is the same either way.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing

from brain.connectors.files import groups, links_policy, names_policy, root_guard, scan_calc
from brain.connectors.files.backend import ShareBackend
from brain.connectors.files.config_policy import ShareConfig
from brain.connectors.files.scan import assess
from brain.connectors.files.walk import Visit, WalkStats, walk
from brain.core.connector_api import (
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    ItemRef,
    KnownItems,
)

COLLECTION_ID = "share"


def _item(visit: Visit, path: str, revision: str, reason: str | None) -> DiscoveredItem | None:
    item_id = scan_calc.external_id(visit.entry.file_id)
    ref = ItemRef(item_id, path, revision)
    if reason is None:
        return DiscoveredItem(ref, COLLECTION_ID, "available")
    return DiscoveredItem(ref, COLLECTION_ID, "skipped", reason)


async def _discovered(
    backend: ShareBackend, config: ShareConfig, max_bytes: int, visit: Visit
) -> DiscoveredItem | None:
    path = names_policy.join(visit.segments)
    entry = visit.entry
    if path is None or (entry.kind == "directory" and visit.reason is None):
        return None
    marker = scan_calc.meta_revision(entry)
    reason = visit.reason if entry.kind == "directory" else scan_calc.file_reason(entry)
    if reason is not None:
        return _item(visit, path, marker, reason)
    if links_policy.link(config.base_url, visit.segments) is None:
        return _item(visit, path, marker, scan_calc.LINK_TOO_LONG)
    assessed = await assess(backend, visit, max_bytes)
    if assessed is None:
        return None
    return _item(visit, path, assessed.revision, None)


def _to_read(config: ShareConfig, max_bytes: int, visit: Visit) -> int:
    """The bytes :func:`_discovered` will read for ``visit``, by its listed size."""
    entry = visit.entry
    if entry.kind != "file" or scan_calc.file_reason(entry) is not None or entry.size > max_bytes:
        return 0
    if names_policy.join(visit.segments) is None:
        return 0
    return 0 if links_policy.link(config.base_url, visit.segments) is None else entry.size


async def _grouped(
    visits: AsyncIterator[Visit], config: ShareConfig, max_bytes: int, hash_budget: int
) -> AsyncGenerator[list[Visit]]:
    """``visits`` in order, in groups of the bounds above; no group is empty."""
    group: list[Visit] = []
    size = 0
    async for visit in visits:
        more = _to_read(config, max_bytes, visit)
        if size and size + more > hash_budget:
            yield group
            group, size = [], 0
        group.append(visit)
        size += more
        if len(group) >= groups.SIZE or size >= hash_budget:
            yield group
            group, size = [], 0
    if group:
        yield group


async def _items(
    backend: ShareBackend, config: ShareConfig, max_bytes: int, visits: list[Visit]
) -> list[DiscoveredItem]:
    """The items of one group, read again when it is not confirmed."""

    async def attempt() -> list[DiscoveredItem]:
        found = [await _discovered(backend, config, max_bytes, visit) for visit in visits]
        return [item for item in found if item is not None]

    return await groups.run(backend, attempt)


async def discover(
    backend: ShareBackend,
    config: ShareConfig,
    max_bytes: int,
    known: KnownItems,
    hash_budget: int,
) -> Discovery:
    await root_guard.check(backend, known)
    items: dict[str, DiscoveredItem] = {}
    stats = WalkStats()
    async with (
        aclosing(walk(backend, (), stats)) as visits,
        aclosing(_grouped(visits, config, max_bytes, hash_budget)) as grouped,
    ):
        async for group in grouped:
            for item in await _items(backend, config, max_bytes, group):
                listed = items.get(item.ref.external_id)
                if listed is None or (listed.status == "skipped" and item.status == "available"):
                    items[item.ref.external_id] = item
    collection = DiscoveredCollection(COLLECTION_ID, config.name)
    return Discovery([collection], list(items.values()), partial=stats.partial)
