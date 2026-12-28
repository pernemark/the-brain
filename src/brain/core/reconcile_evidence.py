"""What a reconcile write transaction does to the permission evidence of an item and nothing else
(``brain.core.reconcile_write`` decides which item gets what, and says why).

Every function is called under the lock of the item's asset.
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog import evidence, retired_reads
from brain.core.catalog.errors import CatalogError, UnknownAsset
from brain.core.catalog.snapshot import AssetState
from brain.core.engine_counts import Counts
from brain.core.item_reads import Read
from brain.core.item_writes import record_read, record_withdrawal
from brain.core.job_types import read_clock
from brain.core.reconcile_unit import Unit, Writer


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
    w: Writer,
    conn: psycopg.AsyncConnection[Any],
    unit: Unit,
    current: AssetState | None,
    hold: retired_reads.Hold | None,
) -> None:
    """An item that a retired collection holds or hides, or held when ``held`` asked (``hold`` is
    None: a reinstate came since). Of a held one, what a read made before the retirement takes
    away is written; one that was not read gets nothing, but ``error`` evidence if the guard
    refused it, once in a retirement (``docs/work/M12-96.md`` decision 2)."""
    w.counts.add("retired")
    if current is None or not current.live:
        return
    if hold == retired_reads.HELD:
        if unit.refused is None:
            if unit.read is not None:
                await evidence_only(w, conn, unit.read, current, only_takes_away=True)
            return
        if await evidence.hidden_since_retirement(conn, current.id):
            return
    w.identified = current.external_id
    await evidence.record_unreadable(conn, current.id, "error", read_clock(w.env.clock))
    w.identified = None


async def evidence_only(
    w: Writer,
    conn: psycopg.AsyncConnection[Any],
    read: Read,
    current: AssetState,
    *,
    only_takes_away: bool,
) -> None:
    """Record the read, or only what it takes away (``evidence_withdrawal.record_withdrawal``):
    for an item whose new content was not stored, or that a retired collection holds."""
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
