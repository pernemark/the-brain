"""The writes of a reconcile that bring no listed content: the deletion of an item, and the failure
record of a listed item the guard refused (``brain.core.reconcile_write`` decides which item gets
what, and says why). Each runs in the write transaction, under the lock of the source's
checkpoint."""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog import assets, evidence, snapshot
from brain.core.connector_refusals import RefusedItem
from brain.core.engine_reasons import CONTRACT_VIOLATION
from brain.core.item_writes import record_failure, record_outcome
from brain.core.job_types import read_clock
from brain.core.reconcile_calc import DELETED, FAILED, run_key
from brain.core.reconcile_unit import Unit, Writer


async def delete(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> None:
    if unit.old is None or not unit.old.live:
        return  # a tombstone, a deleted asset or none at all: no new ``deleted`` (M01-9 3)
    w.identified = unit.external_id
    async with conn.transaction():
        applied = await assets.apply_change(
            conn,
            assets.Change(w.source_id, unit.external_id, "deleted", run_key(w.run_id, DELETED)),
        )
        if applied.applied and applied.asset_id is not None:
            await record_outcome(
                conn, applied.asset_id, "deleted", "gone", None, read_clock(w.env.clock)
            )
            w.counts.add("deleted")
        else:
            after = await snapshot.lock_asset(conn, w.source_id, unit.external_id)
            if after is not None and after.live:
                await evidence.record_unreadable(conn, after.id, "error", read_clock(w.env.clock))
                w.counts.add("replayed_live")
    w.identified = None


async def refused(
    w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, entry: RefusedItem
) -> None:
    """The failure record of a listed item the guard refused: its path if that passed, else the
    stored asset's; no stored asset and no path: no asset, counted ``refused``."""
    path = entry.path or (unit.old.path if unit.old is not None else None)
    if path is None:
        w.counts.add("refused")
        return
    w.identified = unit.external_id
    await record_failure(
        conn,
        w.source_id,
        unit.external_id,
        run_key(w.run_id, FAILED),
        path=path,
        reason=CONTRACT_VIOLATION,
        collection_external_id=entry.collection_id,
        title=None,
        source_revision=entry.source_revision,
        now=read_clock(w.env.clock),
    )
    w.identified = None
    w.counts.add("failed")
