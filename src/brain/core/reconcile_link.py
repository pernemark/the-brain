"""Whether and what a reconcile writes of a listed item's link (``docs/work/M12-106.md``
decisions 2 and 3; ``brain.core.reconcile_write`` calls it under the asset's lock).

The link says where the text is, not who may see it: it is written whatever became of the read. The
caller does not call for an item another run changed since the snapshot, one of a retired
collection, one the guard refused, a deletion, or one whose write brought content (the link of that
``fetch`` stands).
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog import links, snapshot
from brain.core.reconcile_unit import Unit, Writer


async def write_link(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> None:
    listed = unit.listed
    if listed is None or listed.canonical_url is None or listed.source_revision is None:
        return
    current = await snapshot.lock_asset(conn, w.source_id, unit.external_id)
    # Read again under the lock: what this write of the item left of it.
    if (
        current is None
        or not current.live
        or current.current_revision_id is None
        or current.revision_source != listed.source_revision
        or current.path != listed.ref.path
        or current.collection != listed.collection_id
    ):
        return
    await links.write_listed(
        conn,
        current.id,
        current.current_revision_id,
        link=listed.canonical_url,
        history=unit.history,
    )
