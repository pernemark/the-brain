"""Test harness of the operator app (M12-1). Synthetic data only; real PostgreSQL.

The app is ``create_operator_app`` with the fake authenticator, an injected UTC clock and a
connection factory that counts its borrows. The seeding helpers write rows with plain SQL into the
test's own database.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import psycopg
from fastapi import FastAPI

from brain.config import Settings
from brain.core import service_identities as si
from brain.core.identity import CallerAuthenticator
from brain.operations.app import create_operator_app
from brain.testing.fake_identity import FakeAuthenticator

AConn = psycopg.AsyncConnection[Any]
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
REQUEST_ID = "fixed-request-id"
OPERATOR = "ops-monitor"
UNAUTHORIZED_BODY = b'{"detail":"invalid_credentials"}'
FORBIDDEN_BODY = b'{"detail":"forbidden"}'
UNAVAILABLE_BODY = b'{"detail":"unavailable"}'


class Clock:
    """A settable UTC clock for the scrape (the fake authenticator keeps the real time)."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class CountingConnections:
    """A connection factory over ``url`` that counts borrows; ``wrap`` may proxy a connection."""

    def __init__(self, url: str, wrap: Callable[[AConn], Any] | None = None) -> None:
        self.url = url
        self.wrap = wrap
        self.borrows = 0

    def __call__(self) -> AbstractAsyncContextManager[Any]:
        return self._connect()

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Any]:
        self.borrows += 1
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            yield conn if self.wrap is None else self.wrap(conn)


@dataclass
class Collector:
    """A collector that records its calls and returns fixed samples (or raises)."""

    samples: Sequence[object] = ()
    error: BaseException | None = None
    calls: int = 0

    def __call__(self) -> Iterable[object]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.samples)


@dataclass
class Harness:
    app: FastAPI
    fake: FakeAuthenticator
    connections: Any
    clock: Clock
    collectors: list[Collector] = field(default_factory=list)

    def token(self, kind: str = "service", name: str = OPERATOR) -> str:
        return self.fake.issue(kind, name, HOUR)  # type: ignore[arg-type]

    async def get(
        self, token: str | None = None, *, headers: list[tuple[str, str]] | None = None
    ) -> httpx.Response:
        sent: list[tuple[str, str]] = [("X-Request-ID", REQUEST_ID)]
        if token is not None:
            sent.append(("Authorization", f"Bearer {token}"))
        sent.extend(headers or [])
        return await fetch(self.app, "/metrics", sent)


async def fetch(app: FastAPI, path: str, headers: list[tuple[str, str]]) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, headers=headers)


def settings(**changes: Any) -> Settings:
    values: dict[str, Any] = {"operator_identities": [OPERATOR], **changes}
    return Settings(**values)


def build(
    url: str,
    *,
    authenticator: CallerAuthenticator | None = None,
    collectors: Sequence[Collector] = (),
    connections: Any = None,
    clock: Clock | None = None,
    fake: FakeAuthenticator | None = None,
    **changes: Any,
) -> Harness:
    fake = fake or FakeAuthenticator()
    connections = connections or CountingConnections(url)
    clock = clock or Clock()
    app = create_operator_app(
        settings(**changes),
        authenticator=fake if authenticator is None else authenticator,
        collectors=collectors,
        connections=connections,
        clock=clock,
    )
    return Harness(app, fake, connections, clock, list(collectors))


def raw(response: httpx.Response) -> tuple[int, list[tuple[str, str]], bytes]:
    """Everything a caller sees: status, every header (sorted) and the body."""
    return response.status_code, sorted(response.headers.multi_items()), response.content


async def operator(conn: AConn, name: str = OPERATOR, *, enabled: bool = True, **kw: Any) -> None:
    await si.upsert(conn, name, enabled=enabled, **kw)


async def source(
    conn: AConn,
    connector_type: str,
    name: str,
    *,
    enabled: bool = True,
    config: dict[str, Any] | None = None,
    schedule: str | None = None,
) -> UUID:
    cursor = await conn.execute(
        "INSERT INTO sources (connector_type, name, config, schedule, enabled)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (connector_type, name, json.dumps(config or {}), schedule, enabled),
    )
    row = await cursor.fetchone()
    assert row is not None
    return UUID(str(row[0]))


async def run(
    conn: AConn,
    source_id: UUID,
    kind: str,
    status: str,
    started: datetime,
    finished: datetime | None = None,
    *,
    counts: dict[str, Any] | None = None,
    job_key: str | None = None,
) -> None:
    if status != "running" and finished is None:
        finished = started + timedelta(minutes=1)
    await conn.execute(
        "INSERT INTO sync_runs (source_id, kind, job_key, started_at, finished_at, status, counts)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (source_id, kind, job_key, started, finished, status, json.dumps(counts or {})),
    )


async def job(
    conn: AConn,
    kind: str,
    state: str,
    run_after: datetime,
    *,
    key: str,
    created_at: datetime | None = None,
    payload: dict[str, Any] | None = None,
    lease_owner: str | None = None,
    last_error: str | None = None,
) -> None:
    created = created_at or run_after - timedelta(hours=5)
    lease_until = run_after + HOUR if state == "running" else None
    owner = (lease_owner or "worker-1") if state == "running" else None
    await conn.execute(
        "INSERT INTO jobs (kind, payload, idempotency_key, state, run_after, lease_owner,"
        " lease_until, last_error, created_at, updated_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            kind,
            json.dumps(payload or {}),
            key,
            state,
            run_after,
            owner,
            lease_until,
            last_error,
            created,
            created,
        ),
    )
