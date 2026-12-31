"""The write of a listed item's content in a reconcile, and the failure record when the catalog
refuses it (``brain.core.reconcile_write`` decides which item gets what, and says why)."""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog import assets, replays
from brain.core.engine_counts import Counts
from brain.core.item_writes import behind_source, record_failure, record_outcome
from brain.core.job_types import read_clock
from brain.core.reconcile_calc import FAILED, run_key
from brain.core.reconcile_unit import Unit, Writer, change_of


async def apply(
    w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, counts: Counts
) -> tuple[bool, bool]:
    """Write the item. Whether the asset now is what the write makes it (no: a replayed key left it
    as an earlier attempt wrote it, and the source has changed since), and whether this write
    brought content, so that the link of its ``fetch`` stands (M12-106)."""
    item, fetch = unit.item, unit.fetch
    assert item is not None
    change = change_of(w, unit)
    behind = await behind_source(conn, w.source_id, unit.external_id, item.source_revision, fetch)
    applied = await assets.apply_change(conn, change)
    counts.add(applied.kind if applied.applied and applied.kind else "replayed")
    if fetch is not None:
        counts.add(fetch.status)
    if applied.applied and applied.asset_id is not None and applied.kind is not None:
        # a replayed key changed no catalog row, so it changes no coverage
        status, reason = (fetch.status, fetch.reason) if fetch else ("skipped", item.reason)
        await record_outcome(
            conn,
            applied.asset_id,
            applied.kind,
            status,
            reason,
            read_clock(w.env.clock),
            behind=behind,
        )
    brought = applied.applied and fetch is not None and fetch.content is not None
    return applied.applied or await replays.holds(conn, change), brought


async def failed(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, reason: str) -> None:
    item = unit.item
    assert item is not None
    content = unit.fetch.content if unit.fetch is not None else None
    revision = None
    if unit.ingest:
        revision = content.source_revision if content else item.source_revision
    elif unit.recheck:  # the listed revision is the current one: the record never moves it
        revision = item.source_revision
    w.identified = unit.external_id
    await record_failure(
        conn,
        w.source_id,
        unit.external_id,
        run_key(w.run_id, FAILED),
        path=item.path or unit.external_id,
        reason=reason,
        collection_external_id=item.collection_id,
        title=None,
        source_revision=revision,
        now=read_clock(w.env.clock),
    )
    w.identified = None
    w.counts.add("failed")
