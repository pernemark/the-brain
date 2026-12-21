"""The sweep of stale runs (M12-9): a ``sync_runs`` row left ``running`` by a run that no longer
has a live job lease is marked ``failed`` with ``error_class`` ``RunAbandoned``. Nothing is deleted.

Decisions (``docs/work/M12-9.md``):

1. Stale means "no live lease of the attempt that started it". A ``running`` run with a
   ``job_attempt`` is stale when no ``jobs`` row has ``idempotency_key = job_key``, state
   ``running``, ``attempts = job_attempt`` and ``lease_until > now - grace``. The job being gone,
   finished, ``failed``, ``queued`` or leased by a later attempt all count as "no live lease". Age
   alone never makes an owned run stale, so a long backfill whose heartbeats hold its lease is
   never swept. ``grace`` (``BRAIN_SYNC_RUN_STALE_GRACE_SECONDS``) absorbs clock skew between
   hosts and a late heartbeat.
2. A ``running`` row with no ``job_attempt`` (from before migration 0010, or from a worker not yet
   upgraded) is stale once it started a day ago (``maintenance_policy.UNOWNED_RUN_STALE_AFTER``).
3. Swept means ``failed``, not a new status: ``finished_at = greatest(now, started_at)`` and the
   counts already written are kept, with ``error_class`` added.
4. Fencing: step 1 reads the candidates with the attempt it saw, step 2 marks each in its own short
   transaction and only if the row is still ``running`` with that attempt. A run revived by a
   reconcile retry, or finished by its owner in between, is skipped silently.

The sweep writes only ``sync_runs``. It logs the run id, source id and kind of each swept row,
never a key, a payload or an error text.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from brain.core.engine_errors import RunAbandoned
from brain.core.maintenance_policy import check_now, unowned_started_before

logger = logging.getLogger(__name__)

_CANDIDATES = (
    "SELECT r.id, r.source_id, r.kind, r.job_attempt FROM sync_runs r WHERE r.status = 'running' "
    "AND ((r.job_attempt IS NOT NULL AND NOT EXISTS (SELECT 1 FROM jobs j "
    "WHERE j.idempotency_key = r.job_key AND j.state = 'running' AND j.attempts = r.job_attempt "
    "AND j.lease_until > %(live_after)s)) "
    "OR (r.job_attempt IS NULL AND r.started_at <= %(unowned_before)s)) "
    "ORDER BY r.started_at, r.id"
)
_MARK = (
    "UPDATE sync_runs SET status = 'failed', finished_at = greatest(%(now)s, started_at), "
    "counts = counts || %(error)s WHERE id = %(id)s AND status = 'running' "
    "AND job_attempt IS NOT DISTINCT FROM %(seen)s RETURNING id"
)


@dataclass(frozen=True, slots=True)
class SweptRun:
    run_id: UUID
    source_id: UUID
    kind: str


async def sweep(
    conn: psycopg.AsyncConnection[Any], now: datetime, grace: timedelta
) -> list[SweptRun]:
    """Mark every stale run ``failed``; return the rows this call marked.

    A lease that ends after ``now - grace`` is live. ``conn`` must not be inside a transaction:
    the read and each mark are transactions of their own."""
    live_after = check_now(now) - grace
    async with conn.transaction():
        cursor = await conn.execute(
            _CANDIDATES.encode(),
            {"live_after": live_after, "unowned_before": unowned_started_before(now)},
        )
        candidates = await cursor.fetchall()
    swept: list[SweptRun] = []
    error = Jsonb({"error_class": RunAbandoned.__name__})
    for run_id, source_id, kind, seen in candidates:
        async with conn.transaction():
            marked = await conn.execute(
                _MARK.encode(), {"now": now, "error": error, "id": run_id, "seen": seen}
            )
            if await marked.fetchone() is None:
                continue
        run = SweptRun(run_id, source_id, kind)
        swept.append(run)
        logger.info(
            "run abandoned",
            extra={
                "fields": {
                    "run_id": str(run.run_id),
                    "source_id": str(run.source_id),
                    "kind": run.kind,
                }
            },
        )
    return swept
