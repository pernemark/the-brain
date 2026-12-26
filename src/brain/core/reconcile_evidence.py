"""What a reconcile write transaction does to the permission evidence of an item and nothing else
(``brain.core.reconcile_write`` decides which item gets what, and says why).

Every function is called under the lock of the item's asset.
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog import evidence
from brain.core.catalog.errors import CatalogError, UnknownAsset
from brain.core.catalog.snapshot import AssetState
from brain.core.engine_counts import Counts
from brain.core.item_reads import Read
from brain.core.item_writes import record_read, record_withdrawal
from brain.core.job_types import read_clock
from brain.core.reconcile_unit import Writer


async def hidden_since(
    conn: psycopg.AsyncConnection[Any], old: AssetState | None, current: AssetState | None
) -> bool:
    """Whether the live asset, locked and as it is before this write, got ``error`` evidence after
    the snapshot."""
    if current is None or not current.live or current.evidence is None:
        return False
    if old is not None and old.evidence == current.evidence:
        return False
    return await evidence.is_error(conn, current.evidence)


async def retired(
    w: Writer, conn: psycopg.AsyncConnection[Any], current: AssetState | None, *, hide: bool
) -> None:
    if hide and current is not None and current.live:
        w.identified = current.external_id
        await evidence.record_unreadable(conn, current.id, "error", read_clock(w.env.clock))
        w.identified = None
    w.counts.add("retired")


async def evidence_only(
    w: Writer,
    conn: psycopg.AsyncConnection[Any],
    read: Read,
    current: AssetState,
    *,
    only_takes_away: bool,
) -> None:
    """Record the read, or only what it takes away (``evidence_withdrawal.record_withdrawal``):
    for an item whose new content was not stored."""
    item = Counts()
    record = record_withdrawal if only_takes_away else record_read
    try:
        async with conn.transaction():
            await record(conn, current.id, read, item)
    except UnknownAsset:
        return
    except CatalogError:
        w.identified = current.external_id
        async with conn.transaction():
            await evidence.record_unreadable(conn, current.id, "error", read_clock(w.env.clock))
        w.identified = None
        return
    w.counts.merge(item)
