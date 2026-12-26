"""The coverage inventory: the recorder and the operator's counts (spec D9; M02-6).

``record`` writes the coverage state of one live asset from the events of one observation
(``brain.core.coverage_policy``): it reads the current row, folds the events, and writes the final
state once (an upsert; ``deleted`` removes the row). It runs only inside the transaction that
writes the catalog change that causes it, and that transaction already holds the source's
``sync_checkpoints`` row lock (the sync batch transaction or a reconcile write transaction, M02-5
amendment M02-11 2). The recorder takes no lock of its own: that lock serialises every writer of a
source's rows, so reading the row and writing it back cannot interleave with another writer, and a
rolled-back batch or savepoint takes its coverage change with it. It refuses a connection that is
in no transaction, because an autocommit write would commit apart from the change that causes it.
Lock order is unchanged: the source's checkpoint row, then asset rows, then (here) the coverage
row.

An asset that is deleted gets no row (and loses one it had), whatever the events: a deleted asset
or a tombstone is counted in no state. The asset's collection is copied from the asset at the
moment of writing, and ``updated_at`` moves only when the state or the reason changes. The time is
the engine's injected clock, never the database's.

``finish_pass`` keeps a second, per-source record: whether the latest finished pass of the source
observed all of it (``coverage_sources``). ``last_finished_pass`` reads that record for operator
code (M12-3).

``counts`` is **operator-only and unfiltered**: it counts every live asset of a source whatever
its permission evidence says, so it must never be served to a caller. Counts for callers are
filtered per asset by ``brain.permissions`` (M03-4, ADR 0003 rule 2) and never read this module or
the ``coverage_counts`` view; ``tests/test_architecture.py`` keeps ``brain.api`` and the other
packages away from both.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from brain.core import coverage_policy as policy
from brain.core.coverage_policy import Coverage, Step
from brain.core.utc_times import to_utc


class CoverageError(Exception):
    """A coverage write that cannot be made as asked. Fixed text, never a value. It is not a
    ``CatalogError``: it never sends an item to the failure record, it rolls the batch back."""


async def record(
    conn: psycopg.AsyncConnection[Any], asset_id: UUID, steps: Sequence[Step], now: datetime
) -> Coverage | None:
    """Fold ``steps`` over the asset's row and write the result; returns it (None: no row).

    Only inside the transaction of the catalog change that causes the steps (see the module text).
    """
    if not steps:
        return None
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise CoverageError("coverage is written inside the transaction of the catalog change")
    stamp = to_utc(now)
    if stamp is None:
        raise CoverageError("the time of a coverage change must be timezone-aware")
    cursor = await conn.execute(
        "SELECT source_id, collection_id, deleted_at IS NOT NULL FROM assets WHERE id = %s",
        (asset_id,),
    )
    asset = await cursor.fetchone()
    if asset is None:
        raise CoverageError("unknown asset")
    source_id, collection_id, deleted = asset
    current = await _current(conn, asset_id)
    final = policy.fold(current, tuple(steps))  # also validates every event and reason
    if deleted:
        final = None  # a deleted asset or a tombstone is counted in no state
    if final is None:
        await conn.execute("DELETE FROM coverage_items WHERE asset_id = %s", (asset_id,))
        return None
    await conn.execute(
        "INSERT INTO coverage_items (asset_id, source_id, collection_id, state, reason, "
        "updated_at) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (asset_id) DO UPDATE SET "
        "collection_id = EXCLUDED.collection_id, updated_at = CASE WHEN "
        "(coverage_items.state, coverage_items.reason) IS NOT DISTINCT FROM "
        "(EXCLUDED.state, EXCLUDED.reason) THEN coverage_items.updated_at "
        "ELSE EXCLUDED.updated_at END, state = EXCLUDED.state, reason = EXCLUDED.reason",
        (asset_id, source_id, collection_id, final.state, final.reason, stamp),
    )
    return final


async def follow(conn: psycopg.AsyncConnection[Any], asset_id: UUID) -> None:
    """The row's copy of the asset's collection, after a write of that alone
    (``docs/work/M12-96.md``, amendment 2). State, reason and time stay."""
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise CoverageError("coverage is written inside the transaction of the catalog change")
    await conn.execute(
        "UPDATE coverage_items c SET collection_id = a.collection_id FROM assets a "
        "WHERE a.id = c.asset_id AND c.asset_id = %s",
        (asset_id,),
    )


async def forget(conn: psycopg.AsyncConnection[Any], asset_ids: Sequence[UUID]) -> None:
    """Delete the rows of purged assets (``docs/work/M12-6.md``), in the purge's transaction, which
    holds the source's ``sync_checkpoints`` row lock like every other writer here."""
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise CoverageError("coverage is written inside the transaction of the catalog change")
    await conn.execute("DELETE FROM coverage_items WHERE asset_id = ANY(%s)", (list(asset_ids),))


async def finish_pass(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, partial: bool, now: datetime
) -> None:
    """Keep the outcome of the source's latest finished pass (sync or reconcile): whether it was
    partial. A source with no row has finished no pass, and reads as partial.

    Only inside the transaction that finishes the pass, which holds the source's
    ``sync_checkpoints`` row lock; this is the one writer of the note.
    """
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise CoverageError("coverage is written inside the transaction of the catalog change")
    stamp = to_utc(now)
    if stamp is None:
        raise CoverageError("the time of a coverage change must be timezone-aware")
    await conn.execute(
        "INSERT INTO coverage_sources (source_id, partial, finished_at) VALUES (%s, %s, %s) "
        "ON CONFLICT (source_id) DO UPDATE SET partial = EXCLUDED.partial, "
        "finished_at = EXCLUDED.finished_at",
        (source_id, partial, stamp),
    )


@dataclass(frozen=True)
class FinishedPass:
    """The source's latest finished pass; ``partial``: it did not observe the whole source."""

    finished_at: datetime
    partial: bool


async def last_finished_pass(
    conn: psycopg.AsyncConnection[Any], source_id: UUID
) -> FinishedPass | None:
    """The source's latest finished pass (sync or reconcile), or None if it has finished none.
    **Operator-only**: it answers for any source, whatever the caller may see. Callers get
    ``brain.permissions.source_notes``."""
    cursor = await conn.execute(
        "SELECT finished_at, partial FROM coverage_sources WHERE source_id = %s", (source_id,)
    )
    row = await cursor.fetchone()
    return None if row is None else FinishedPass(row[0], row[1])


async def _current(conn: psycopg.AsyncConnection[Any], asset_id: UUID) -> Coverage | None:
    cursor = await conn.execute(
        "SELECT state, reason FROM coverage_items WHERE asset_id = %s", (asset_id,)
    )
    row = await cursor.fetchone()
    return None if row is None else Coverage(row[0], row[1])


@dataclass(frozen=True)
class CollectionCounts:
    """The live assets of one collection of a source (``collection_id`` None: no collection) by
    state. ``total`` counts live assets, not rows: ``states_sum`` is less when an asset has no
    row. ``retired`` says that the collection is retired, or that its row is missing (unknown, D5):
    its items are still counted (D9), as they were at the retire."""

    collection_id: UUID | None
    discovered: int
    indexed: int
    stale: int
    denied: int
    skipped: int
    failed: int
    total: int
    retired: bool

    @property
    def states_sum(self) -> int:
        return (
            self.discovered + self.indexed + self.stale + self.denied + self.skipped + self.failed
        )


async def counts(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> list[CollectionCounts]:
    """Coverage counts of one source, per collection. **Operator-only and unfiltered**: every
    live asset is counted whatever its permission evidence says. It is never a caller's answer;
    caller-facing counts are filtered per asset by ``brain.permissions`` (M03-4)."""
    cursor = await conn.execute(
        "SELECT v.collection_id, v.discovered, v.indexed, v.stale, v.denied, v.skipped, v.failed, "
        "v.total, v.collection_id IS NOT NULL AND (c.id IS NULL OR c.retired_at IS NOT NULL) "
        "FROM coverage_counts v LEFT JOIN collections c "
        "ON c.id = v.collection_id AND c.source_id = v.source_id "
        "WHERE v.source_id = %s ORDER BY v.collection_id NULLS FIRST",
        (source_id,),
    )
    return [
        CollectionCounts(None if row[0] is None else UUID(str(row[0])), *row[1:])
        for row in await cursor.fetchall()
    ]
