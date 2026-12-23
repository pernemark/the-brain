"""``sync_runs``: one row per sync or reconcile run (migrations 0006 and 0010).

Each call is its own short transaction, separate from the batch transaction of the run, so a batch
that rolls back still leaves its run with a non-success status and the error class in ``counts``.
``counts`` holds integers and, after a failure, ``error_class`` (a class name, never exception
text).

Ownership and fencing (M12-9). A run records the key and the attempt of the job that started it
(``job_key``, ``job_attempt``). ``set_counts`` and ``finish`` write only a row that is still
``running`` and still owned by the caller's attempt, and say whether they did (``True``): a run the
stale-run sweep marked ``failed``, or that a later attempt of a retried reconcile took over, is
never overwritten by a late writer. The caller decides what a ``False`` means.

``fetched_bytes`` (M12-21) is added to the run's column, never replaced, so the attempts of a
retried reconcile add up; ``start`` leaves it alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from brain.core.catalog.errors import InvalidInput

KINDS = ("backfill", "incremental", "reconcile")
STATUSES = ("succeeded", "failed")


def _check_owner(job_key: object, job_attempt: object) -> None:
    if type(job_key) is not str or not job_key.strip():
        raise InvalidInput("a run needs the key of the job that starts it")
    if type(job_attempt) is not int or job_attempt < 1:
        raise InvalidInput("a run needs the attempt of the job that starts it (at least 1)")


async def start(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    kind: str,
    now: datetime,
    *,
    job_key: str,
    job_attempt: int,
) -> UUID:
    """Insert a run (status ``running``) owned by this attempt of the job. A reconcile run with a
    ``job_key`` that exists is reused and now owned by the new attempt: a retried job keeps its run,
    so its per-run change keys are replayed, never new ones."""
    _check_owner(job_key, job_attempt)
    async with conn.transaction():
        cursor = await conn.execute(
            "INSERT INTO sync_runs (source_id, kind, job_key, job_attempt, started_at) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (job_key) WHERE kind = 'reconcile' AND job_key IS NOT NULL "
            "DO UPDATE SET started_at = EXCLUDED.started_at, finished_at = NULL, "
            "status = 'running', counts = '{}', job_attempt = EXCLUDED.job_attempt RETURNING id",
            (source_id, kind, job_key, job_attempt, now),
        )
        row = await cursor.fetchone()
    assert row is not None
    return UUID(str(row[0]))


async def set_counts(
    conn: psycopg.AsyncConnection[Any],
    run_id: UUID,
    counts: Mapping[str, int | str],
    *,
    job_attempt: int,
    fetched_bytes: int = 0,
) -> bool:
    """Replace the counts of a run this attempt still owns; ``False`` (nothing changed) if not."""
    async with conn.transaction():
        cursor = await conn.execute(
            "UPDATE sync_runs SET counts = %s, fetched_bytes = fetched_bytes + %s "
            "WHERE id = %s AND status = 'running' AND job_attempt = %s",
            (Jsonb(dict(counts)), fetched_bytes, run_id, job_attempt),
        )
    return cursor.rowcount == 1


async def finish(
    conn: psycopg.AsyncConnection[Any],
    run_id: UUID,
    status: str,
    counts: Mapping[str, int | str],
    now: datetime,
    *,
    job_attempt: int,
    fetched_bytes: int = 0,
) -> bool:
    """End a run this attempt still owns; ``False`` (nothing changed) if swept or taken over."""
    async with conn.transaction():
        cursor = await conn.execute(
            "UPDATE sync_runs SET status = %s, counts = %s, finished_at = %s, "
            "fetched_bytes = fetched_bytes + %s "
            "WHERE id = %s AND status = 'running' AND job_attempt = %s",
            (status, Jsonb(dict(counts)), now, fetched_bytes, run_id, job_attempt),
        )
    return cursor.rowcount == 1
