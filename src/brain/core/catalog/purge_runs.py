"""The record of the last purge (M12-24, ``docs/work/M12-24.md`` decisions 1 to 3; spec D9, D13).

``purge_record`` holds at most one row, of times and counts, which each recorded run replaces.
This is its one write; the operator metrics only read it. Every argument is a time or an integer,
so that nothing else can reach the row.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final

import psycopg

# The database's time is the time of the record. ``last_success_at`` is NULL in the new row of a
# run with a failed step, and then the stored one stays.
_RECORD: Final = (
    "INSERT INTO purge_record AS held (started_at, finished_at, last_success_at, failed_steps, "
    "due_deleted, due_retired, due_removed, left_deleted, left_retired, left_removed) "
    "VALUES (%(started_at)s, now(), CASE WHEN %(failed_steps)s::bigint = 0 THEN now() END, "
    "%(failed_steps)s, %(due_deleted)s, %(due_retired)s, %(due_removed)s, "
    "%(left_deleted)s, %(left_retired)s, %(left_removed)s) "
    "ON CONFLICT (id) DO UPDATE SET started_at = excluded.started_at, "
    "finished_at = excluded.finished_at, "
    "last_success_at = coalesce(excluded.last_success_at, held.last_success_at), "
    "failed_steps = excluded.failed_steps, due_deleted = excluded.due_deleted, "
    "due_retired = excluded.due_retired, due_removed = excluded.due_removed, "
    "left_deleted = excluded.left_deleted, left_retired = excluded.left_retired, "
    "left_removed = excluded.left_removed"
)


async def record(
    conn: psycopg.AsyncConnection[Any],
    *,
    started_at: datetime,
    failed_steps: int,
    due_deleted: int,
    due_retired: int,
    due_removed: int,
    left_deleted: int,
    left_retired: int,
    left_removed: int,
) -> None:
    """Replace the record with that of one run, in a transaction of its own."""
    bound = {
        "started_at": started_at,
        "failed_steps": failed_steps,
        "due_deleted": due_deleted,
        "due_retired": due_retired,
        "due_removed": due_removed,
        "left_deleted": left_deleted,
        "left_retired": left_retired,
        "left_removed": left_removed,
    }
    async with conn.transaction():
        await conn.execute(_RECORD, bound)
