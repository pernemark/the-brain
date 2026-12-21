"""``sync_runs``: one row per sync or reconcile run (migration 0006).

Each call is its own short transaction, separate from the batch transaction of the run, so a batch
that rolls back still leaves its run with a non-success status and the error class in ``counts``.
``counts`` holds integers and, after a failure, ``error_class`` (a class name, never exception
text).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

KINDS = ("backfill", "incremental", "reconcile")
STATUSES = ("succeeded", "failed")


async def start(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    kind: str,
    now: datetime,
    job_key: str | None = None,
) -> UUID:
    """Insert a run (status ``running``). A reconcile run with a ``job_key`` that exists is reused:
    a retried job keeps its run, so its per-run change keys are replayed, never new ones."""
    async with conn.transaction():
        cursor = await conn.execute(
            "INSERT INTO sync_runs (source_id, kind, job_key, started_at) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (job_key) WHERE kind = 'reconcile' AND job_key IS NOT NULL "
            "DO UPDATE SET started_at = EXCLUDED.started_at, finished_at = NULL, "
            "status = 'running', counts = '{}' RETURNING id",
            (source_id, kind, job_key, now),
        )
        row = await cursor.fetchone()
    assert row is not None
    return UUID(str(row[0]))


async def set_counts(
    conn: psycopg.AsyncConnection[Any], run_id: UUID, counts: Mapping[str, int | str]
) -> None:
    async with conn.transaction():
        await conn.execute(
            "UPDATE sync_runs SET counts = %s WHERE id = %s", (Jsonb(dict(counts)), run_id)
        )


async def finish(
    conn: psycopg.AsyncConnection[Any],
    run_id: UUID,
    status: str,
    counts: Mapping[str, int | str],
    now: datetime,
) -> None:
    async with conn.transaction():
        await conn.execute(
            "UPDATE sync_runs SET status = %s, counts = %s, finished_at = %s WHERE id = %s",
            (status, Jsonb(dict(counts)), now, run_id),
        )
