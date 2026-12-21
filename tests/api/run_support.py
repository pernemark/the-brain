"""Test harness for the run identity (M03-3 criterion 7). Synthetic data only.

The app is ``create_app`` with the fake identity adapters and a real PostgreSQL database of the
test's own; the test-only route ``/_test/run`` (never part of ``create_app``) returns a summary of
the ``RunContext`` and keeps the object in ``Harness.seen``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

import httpx
import psycopg
from fastapi import Depends, FastAPI

from brain.api.app import create_app
from brain.api.run_identity import (
    ConnectionFactory,
    RunContext,
    RunIdentityConfig,
    install,
    run_context,
)
from brain.config import Settings
from brain.core import service_identities as si
from brain.core.catalog import sources
from brain.core.identity import Caller, CallerAuthenticator, MappingProvider
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider

AConn = psycopg.AsyncConnection[Any]
TEST_ROUTE = "/_test/run"
REQUEST_ID = "fixed-request-id"
HOUR = timedelta(hours=1)
# Synthetic principals in a synthetic connector namespace.
TEAM_A = "fake:team/org-a/alpha"
TEAM_B = "fake:team/org-a/beta"
UNAUTHORIZED_BODY = b'{"detail":"invalid_credentials"}'
FORBIDDEN_BODY = b'{"detail":"forbidden"}'
UNAVAILABLE_BODY = b'{"detail":"unavailable"}'
INVALID_SOURCES_BODY = b'{"detail":"invalid_sources"}'


class Clock:
    """A settable clock for the fake authenticator."""

    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def connections_to(url: str) -> ConnectionFactory:
    """Short-lived autocommit connections to ``url`` (a URL from the test fixtures)."""

    @asynccontextmanager
    async def connect() -> AsyncIterator[AConn]:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            yield conn

    return connect


class CountingAuthenticator:
    """Wraps an authenticator and counts the calls that reach it."""

    def __init__(self, inner: CallerAuthenticator) -> None:
        self.inner = inner
        self.calls = 0

    async def authenticate(self, credentials: str) -> Caller:
        self.calls += 1
        return await self.inner.authenticate(credentials)


@dataclass
class Harness:
    app: FastAPI
    fake: FakeAuthenticator
    authenticator: CountingAuthenticator
    mapping: FakeMappingProvider
    seen: list[RunContext] = field(default_factory=list)

    def user_token(self, identity: str = "alice") -> str:
        return self.fake.issue("user", identity, HOUR)

    def service_token(self, name: str) -> str:
        return self.fake.issue("service", name, HOUR)

    def configure(self, **changes: Any) -> None:
        """Replace parts of the installed run identity configuration (adapters, time-outs)."""
        config = self.app.state.run_identity
        assert type(config) is RunIdentityConfig
        install(self.app, dataclasses.replace(config, **changes))

    async def get(
        self,
        token: str | None = None,
        *,
        sources: str | None = None,
        headers: Mapping[str, str] | list[tuple[str, str]] | None = None,
        params: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        sent: list[tuple[str, str]] = [("X-Request-ID", REQUEST_ID)]
        if token is not None:
            sent.append(("Authorization", f"Bearer {token}"))
        if sources is not None:
            sent.append(("X-Brain-Sources", sources))
        if headers is not None:
            sent.extend(headers.items() if isinstance(headers, Mapping) else headers)
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(TEST_ROUTE, headers=sent, params=params)


def summary(ctx: RunContext) -> dict[str, Any]:
    return {
        "kind": ctx.subject.kind,
        "principals": sorted(p.value for p in ctx.scope.principals),
        "sources": sorted(str(s) for s in ctx.scope.sources),
        "warnings": list(ctx.warnings),
    }


def build(
    url: str,
    *,
    mapping: FakeMappingProvider | None = None,
    authenticator: CallerAuthenticator | None = None,
    mapping_provider: MappingProvider | None = None,
    connections: ConnectionFactory | None = None,
    now: Callable[[], datetime] | None = None,
) -> Harness:
    fake = FakeAuthenticator() if now is None else FakeAuthenticator(now=now)
    counting = CountingAuthenticator(fake if authenticator is None else authenticator)
    mapped = mapping or FakeMappingProvider(
        members={"alice": ["team-a"]},
        groups={"team-a": [TEAM_A]},
        direct={"bob": [TEAM_B]},
    )
    app = create_app(
        Settings(),
        {},
        authenticator=counting,
        mapping_provider=mapped if mapping_provider is None else mapping_provider,
        connections=connections_to(url) if connections is None else connections,
    )
    harness = Harness(app, fake, counting, mapped)

    async def test_only_run(ctx: Annotated[RunContext, Depends(run_context)]) -> dict[str, Any]:
        harness.seen.append(ctx)
        return summary(ctx)

    app.add_api_route(TEST_ROUTE, test_only_run, methods=["GET"])
    return harness


async def new_source(conn: AConn, *, enabled: bool = True) -> UUID:
    created = await sources.upsert(
        conn, name=f"source-{uuid4()}", connector_type="fake", enabled=enabled
    )
    return created.id


async def set_enabled(conn: AConn, source_id: UUID, enabled: bool) -> None:
    await conn.execute("UPDATE sources SET enabled = %s WHERE id = %s", (enabled, source_id))


async def new_service(
    conn: AConn,
    name: str,
    source_ids: list[UUID],
    principals: tuple[str, ...] = (TEAM_B,),
    *,
    enabled: bool = True,
) -> None:
    await si.upsert(conn, name, enabled=enabled)
    await si.set_principals(conn, name, list(principals))
    await si.set_sources(conn, name, source_ids)


def ids(*values: UUID) -> str:
    return ",".join(str(value) for value in values)


def raw(response: httpx.Response) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    """Everything a client sees of a response, for byte-for-byte comparison."""
    return response.status_code, list(response.headers.raw), response.content
