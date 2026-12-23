"""The due times the scheduler holds back (``docs/work/M12-20.md`` decision 7), in one query a tick.

A job holds the later due times of its own kind and source while it is ``queued`` and due,
``running``, or ``failed`` by a rate limit (``last_error`` is the class name ``RateLimited``). A
worker that crashed holds nothing for good: its lease expires, and the job is leased again or set
``dead``. Only the live jobs are read, through ``jobs_due_idx``.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.connector_errors import RateLimited

HOLDERS = (
    "SELECT kind, payload->>'source_id', id FROM jobs "
    "WHERE state IN ('queued', 'failed', 'running') AND kind = ANY(%(kinds)s::text[]) "
    "AND payload->>'source_id' IS NOT NULL "
    "AND ((state = 'queued' AND run_after <= %(now)s) OR state = 'running' "
    "OR (state = 'failed' AND last_error = %(limited)s)) "
    "ORDER BY run_after DESC, created_at DESC, id DESC"
)


async def holders(
    conn: psycopg.AsyncConnection[Any], kinds: Collection[str], now: datetime
) -> dict[tuple[str, str], UUID]:
    """The job that holds each ``(kind, source id)``; of several, the oldest due."""
    params = {"kinds": list(kinds), "now": now, "limited": RateLimited.__name__}
    cursor = await conn.execute(HOLDERS.encode(), params)
    return {(kind, source): UUID(str(job)) for kind, source, job in await cursor.fetchall()}
