"""Helpers for the maintenance tests (M12-9): direct inserts of jobs and runs, with the clock the
test chooses. Synthetic data only. Rows are written with SQL so the test, not a handler, decides
every state, attempt and time."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.config import Settings

AConn = psycopg.AsyncConnection[Any]
NOW = datetime(2031, 6, 1, 12, 0, 0, tzinfo=UTC)
DAY = timedelta(days=1)
SUCCEEDED_WINDOW = timedelta(seconds=Settings().job_retention_succeeded_seconds)
DEAD_WINDOW = timedelta(seconds=Settings().job_retention_dead_seconds)
CANARY = "CANARY-9d1e-maintenance"


class Db:
    """An autocommit connection to a database of the test's own, with one source."""

    def __init__(self, conn: AConn, url: str, source_id: UUID) -> None:
        self.conn = conn
        self.url = url
        self.source_id = source_id

    async def rows(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        cursor = await self.conn.execute(query.encode(), params)
        if cursor.description is None:
            return []
        return [tuple(row) for row in await cursor.fetchall()]

    async def one(self, query: str, *params: Any) -> Any:
        found = await self.rows(query, *params)
        assert len(found) == 1, found
        return found[0][0] if len(found[0]) == 1 else found[0]

    async def job(
        self,
        key: str,
        state: str,
        *,
        kind: str = "other",
        updated_at: datetime = NOW,
        run_after: datetime | None = None,
        attempts: int | None = None,
        lease_until: datetime | None = None,
        source_id: UUID | None = None,
        payload: dict[str, Any] | None = None,
        last_error: str | None = None,
    ) -> UUID:
        body = payload if payload is not None else {"source_id": str(source_id or self.source_id)}
        running = state == "running"
        count = attempts if attempts is not None else (0 if state == "queued" else 1)
        new_id = await self.one(
            "INSERT INTO jobs (kind, payload, idempotency_key, state, attempts, run_after, "
            "lease_owner, lease_until, last_error, created_at, updated_at) "
            "VALUES (%s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            kind,
            json.dumps(body),
            key,
            state,
            count,
            run_after or updated_at,
            "w" if running else None,
            (lease_until or updated_at + timedelta(minutes=1)) if running else None,
            last_error,
            updated_at,
            updated_at,
        )
        return UUID(str(new_id))

    async def run(
        self,
        status: str = "running",
        *,
        kind: str = "incremental",
        key: str | None = None,
        attempt: int | None = None,
        started_at: datetime = NOW - timedelta(hours=1),
        finished_at: datetime | None = None,
        counts: dict[str, Any] | None = None,
        source_id: UUID | None = None,
    ) -> UUID:
        done = finished_at if status != "running" else None
        if status != "running" and done is None:
            done = started_at + timedelta(minutes=1)
        new_id = await self.one(
            "INSERT INTO sync_runs (source_id, kind, job_key, job_attempt, started_at, "
            "finished_at, status, counts) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb) "
            "RETURNING id",
            source_id or self.source_id,
            kind,
            key,
            attempt,
            started_at,
            done,
            status,
            json.dumps(counts or {}),
        )
        return UUID(str(new_id))

    async def keys(self) -> set[str]:
        return {r[0] for r in await self.rows("SELECT idempotency_key FROM jobs")}

    async def run_row(self, run_id: UUID) -> tuple[str, datetime | None, dict[str, Any]]:
        row = await self.one(
            "SELECT status, finished_at, counts FROM sync_runs WHERE id = %s", run_id
        )
        return (row[0], row[1], row[2])


def new_key(label: str = "k") -> str:
    return f"{label}:{uuid4()}"
