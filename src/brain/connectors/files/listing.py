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

Before the walk the root guard runs (``root_guard``, ``docs/work/M04-8.md`` decision 6): an empty or
untrusted root while the source's known items hold a live item fails the call, so reconcile
deletes nothing; a view that cannot answer fails it too.

The result is ``partial`` when the walk left out entries of an unknown number
(``WalkStats.partial``, ``docs/work/M12-44.md``); what is listed is the same either way.
"""

from __future__ import annotations

from contextlib import aclosing

from brain.connectors.files import links_policy, names_policy, root_guard, scan_calc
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


async def discover(
    backend: ShareBackend, config: ShareConfig, max_bytes: int, known: KnownItems
) -> Discovery:
    await root_guard.check(backend, known)
    items: dict[str, DiscoveredItem] = {}
    stats = WalkStats()
    async with aclosing(walk(backend, (), stats)) as visits:
        async for visit in visits:
            item = await _discovered(backend, config, max_bytes, visit)
            if item is None:
                continue
            listed = items.get(item.ref.external_id)
            if listed is None or (listed.status == "skipped" and item.status == "available"):
                items[item.ref.external_id] = item
    collection = DiscoveredCollection(COLLECTION_ID, config.name)
    return Discovery([collection], list(items.values()), partial=stats.partial)
