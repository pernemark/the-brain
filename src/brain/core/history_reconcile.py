"""A new history asks for a reconcile (``docs/work/M12-106.md`` decision 12): only the whole
listing knows everything that is gone, whatever led there.

The job is enqueued in the transaction of the sync's last batch, so an attempt that rolls back
leaves none. The condition is of the state, so what one pass does not ask for the next one does.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core import jobs, scheduled_holds, scheduler
from brain.core.catalog import histories
from brain.core.job_types import Clock


async def ask(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, now: datetime, clock: Clock
) -> None:
    """Enqueue a reconcile if a collection has a history that no whole reconcile has listed. Not
    beside one that is queued, running or held by a rate limit; at most one for each clock hour."""
    if not await histories.unlisted(conn, source_id):
        return
    if (scheduler.RECONCILE, str(source_id)) in await scheduled_holds.holders(
        conn, [scheduler.RECONCILE], now
    ):
        return
    key = f"{scheduler.RECONCILE}:{source_id}:history:{now:%Y-%m-%dT%H}"
    await jobs.enqueue(conn, scheduler.RECONCILE, {"source_id": str(source_id)}, key, clock=clock)
