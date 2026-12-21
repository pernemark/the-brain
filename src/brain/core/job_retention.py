"""Retention of finished jobs (M12-9): ``succeeded`` and ``dead`` jobs are deleted after a window,
unless their idempotency key can still be enqueued again.

Decisions (``docs/work/M12-9.md``, 6 to 10):

6. Finished means ``succeeded`` or ``dead``. A ``queued``, ``running`` or ``failed`` job (a retry is
   scheduled) is never deleted.
7. The windows are counted from ``updated_at``, the time the job reached its final state, and are
   set by ``BRAIN_JOB_RETENTION_SUCCEEDED_SECONDS`` and ``BRAIN_JOB_RETENTION_DEAD_SECONDS``.
8. Scheduler keys: a finished ``sync`` or ``reconcile`` job is kept, whatever its age, while no
   other job of the same kind and the same ``payload->>'source_id'`` has a later ``run_after``.
   While the schedule is unchanged, its latest due time can then never be enqueued again once it
   is deleted. (An operator edit that makes an older, purged due time the latest again runs that
   one once more: harmless, D8.)
9. Pipeline keys (``pipeline:<kind>:<run id>``): kept, whatever the age, while a replay can reach
   them: (a) the run named by ``payload->>'run_id'`` is ``running``; (b) the run's origin job (the
   job whose key is the run's ``job_key``) exists and is not finished, so a reconcile retry would
   reuse the run and enqueue the same keys; (c) another pipeline job of the same run is not
   finished, so a predecessor that completes again would enqueue its followers again. A run row
   that no longer exists, or a legacy run with no ``job_key`` and an origin job already deleted,
   cannot replay.
10. Any other kind has only the window. **An item whose keys must outlive the window adds its own
    keep rule here, with a test, and says so in its work file.**

Rows are deleted in batches of ``PURGE_BATCH``, each its own transaction, picked oldest first with
``FOR UPDATE SKIP LOCKED``: concurrent purges never wait for each other and never delete a row
twice. The purge reads and deletes ``jobs`` only; it never touches ``sync_runs`` or the catalog.
It logs the count only.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

import psycopg

from brain.config import Settings
from brain.core import scheduler
from brain.core.maintenance_policy import PURGE_BATCH, check_now, cutoffs

logger = logging.getLogger(__name__)

_UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
_RUN = f"CASE WHEN j.payload->>'run_id' ~ {_UUID} THEN (j.payload->>'run_id')::uuid END"
_FINISHED = "('succeeded', 'dead')"
_KEEP_SCHEDULED = (
    "(j.kind IN (%(sync)s, %(reconcile)s) AND NOT EXISTS (SELECT 1 FROM jobs n "
    "WHERE n.kind = j.kind AND n.payload->>'source_id' = j.payload->>'source_id' "
    "AND n.run_after > j.run_after))"
)
_KEEP_PIPELINE = (
    "(j.idempotency_key LIKE 'pipeline:%%' AND ("
    f"EXISTS (SELECT 1 FROM sync_runs r WHERE r.id = {_RUN} AND r.status = 'running') "
    "OR EXISTS (SELECT 1 FROM jobs o WHERE o.idempotency_key = "
    f"(SELECT r.job_key FROM sync_runs r WHERE r.id = {_RUN}) AND o.state NOT IN {_FINISHED}) "
    "OR EXISTS (SELECT 1 FROM jobs p WHERE p.idempotency_key LIKE 'pipeline:%%' "
    "AND p.payload->>'run_id' = j.payload->>'run_id' AND p.id <> j.id "
    f"AND p.state NOT IN {_FINISHED})))"
)
PICK = (
    "SELECT j.id FROM jobs j WHERE j.state IN ('succeeded', 'dead') "
    "AND j.updated_at <= greatest(%(succeeded_before)s, %(dead_before)s) "
    "AND ((j.state = 'succeeded' AND j.updated_at <= %(succeeded_before)s) "
    "OR (j.state = 'dead' AND j.updated_at <= %(dead_before)s)) "
    f"AND NOT {_KEEP_SCHEDULED} AND NOT {_KEEP_PIPELINE} "
    "ORDER BY j.updated_at, j.id LIMIT %(batch)s FOR UPDATE OF j SKIP LOCKED"
)
_DELETE = (
    f"WITH picked AS MATERIALIZED ({PICK}) DELETE FROM jobs USING picked WHERE jobs.id = picked.id"
)


def params(now: datetime, settings: Settings, batch: int = PURGE_BATCH) -> dict[str, Any]:
    """The server-side parameters of ``PICK`` (the query-plan test binds the same)."""
    found = cutoffs(now, settings)
    return {
        "succeeded_before": found.succeeded_before,
        "dead_before": found.dead_before,
        "sync": scheduler.SYNC,
        "reconcile": scheduler.RECONCILE,
        "batch": batch,
    }


async def purge(
    conn: psycopg.AsyncConnection[Any],
    now: datetime,
    settings: Settings,
    *,
    stop_event: asyncio.Event | None = None,
) -> int:
    """Delete the finished jobs past their window that no replay can reach; return how many.

    ``conn`` must not be inside a transaction: each batch is its own. Stops after a batch
    that is short, or once ``stop_event`` is set."""
    bound = params(check_now(now), settings)
    total = 0
    while stop_event is None or not stop_event.is_set():
        async with conn.transaction():
            cursor = await conn.execute(_DELETE.encode(), bound)
        deleted = cursor.rowcount
        total += deleted
        if deleted < PURGE_BATCH:
            break
    logger.info("jobs purged", extra={"fields": {"count": total}})
    return total
