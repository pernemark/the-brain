"""The two phases of a run identity (M10-1 criteria 2 and 12), real PostgreSQL, fake adapters.

The identity adapters run before any connection is borrowed; a slow mapping provider holds no pool
connection. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException

from brain.api.run_identity import (
    CallerRun,
    RunIdentityConfig,
    authenticate_run,
    resolve,
    scope_in,
)
from brain.api.snapshot import Connection, snapshot
from brain.config import Settings
from brain.core.identity import Caller, DirectoryIdentity
from brain.core.principals import Principal
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from tests.api.read_support import (
    ASSET,
    ASSETS,
    NOT_FOUND_BODY,
    CountingFactory,
    pool_settings,
    reads_app,
)
from tests.api.run_support import (
    HOUR,
    TEAM_A,
    UNAUTHORIZED_BODY,
    AConn,
    build,
    connections_to,
    new_service,
    new_source,
)

pytestmark = pytest.mark.anyio

NEVER = "00000000-0000-4000-8000-00000000dead"
MAPPING = FakeMappingProvider(members={"alice": ["team-a"]}, groups={"team-a": [TEAM_A]})


class RecordingAuthenticator:
    """The fake authenticator, recording how many connections are open at each call."""

    def __init__(self, inner: FakeAuthenticator, factory: CountingFactory) -> None:
        self.inner = inner
        self.factory = factory
        self.open_at_call: list[int] = []

    async def authenticate(self, credentials: str) -> Caller:
        self.open_at_call.append(self.factory.open)
        return await self.inner.authenticate(credentials)


class RecordingMapping:
    """The fake mapping provider, recording open connections; ``slow`` identities wait on
    ``release``, which nobody sets until the test does."""

    def __init__(self, factory: CountingFactory | None = None) -> None:
        self.factory = factory
        self.open_at_call: list[int] = []
        self.release = asyncio.Event()
        self.waiting = asyncio.Event()

    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        if self.factory is not None:
            self.open_at_call.append(self.factory.open)
        if identity.identity.startswith("slow"):
            self.waiting.set()
            await self.release.wait()
        return await MAPPING.principals_for(DirectoryIdentity("alice"))


async def test_adapters_run_while_no_connection_is_borrowed(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    factory = CountingFactory(connections_to(db_url))
    fake = FakeAuthenticator()
    authenticator = RecordingAuthenticator(fake, factory)
    mapping = RecordingMapping(factory)
    reads = reads_app(Settings(), mapping=mapping, connections=factory, authenticator=authenticator)
    user, service = fake.issue("user", "alice", HOUR), fake.issue("service", "indexer", HOUR)
    for token in (user, service):
        response = await reads.get(ASSETS, token, params={"source": str(source)})
        assert response.status_code == 200
    assert factory.borrowed == 2
    # Through resolve (the identity-only path) as well.
    config = RunIdentityConfig(authenticator, mapping, factory)
    for token in (user, service):
        await resolve(config, [f"Bearer {token}"], [])
    assert factory.borrowed == 4
    assert authenticator.open_at_call == [0, 0, 0, 0]
    assert mapping.open_at_call == [0, 0]


async def test_authenticate_run_borrows_nothing(db_url: str) -> None:
    @asynccontextmanager
    async def refuse() -> AsyncIterator[Connection]:
        raise AssertionError("authenticate_run borrowed a connection")
        yield  # pragma: no cover

    fake = FakeAuthenticator()
    config = RunIdentityConfig(fake, MAPPING, refuse)
    user = await authenticate_run(config, [f"Bearer {fake.issue('user', 'alice', HOUR)}"], [])
    assert type(user) is CallerRun
    assert user.subject is not None
    assert user.subject.kind == "user"
    assert user.requested is None
    assert repr(user) == "<CallerRun user>"
    service = await authenticate_run(
        config, [f"Bearer {fake.issue('service', 'indexer', HOUR)}"], [NEVER]
    )
    assert service.subject is None
    assert service.requested is not None
    assert len(service.requested) == 1
    assert repr(service) == "<CallerRun service>"
    assert "indexer" not in repr(service)
    assert "alice" not in repr(user)


async def test_scope_in_reads_in_the_callers_snapshot_only(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    fake = FakeAuthenticator()
    config = RunIdentityConfig(fake, MAPPING, connections_to(db_url))
    run = await authenticate_run(config, [f"Bearer {fake.issue('user', 'alice', HOUR)}"], [])
    async with config.connections() as conn, snapshot(conn, statement_timeout_ms=10_000):
        ctx = await scope_in(conn, run)
        cursor = await conn.execute(b"SELECT pg_current_xact_id_if_assigned()")
        assert await cursor.fetchone() == (None,)
    assert ctx.scope.sources == frozenset({source})


async def test_a_slow_mapping_provider_holds_no_pool_connection(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    source = await new_source(aconn)
    mapping = RecordingMapping()
    reads = reads_app(pool_settings(db_url, tmp_path), mapping=mapping)
    reads.configure(mapping_timeout=30.0)
    async with reads.app.router.lifespan_context(reads.app):
        slow = asyncio.create_task(
            reads.get(ASSETS, reads.token("user", "slow-one"), params={"source": str(source)})
        )
        await asyncio.wait_for(mapping.waiting.wait(), 5)
        # The pool has one connection: a second request completes while the first is mapping.
        quick = await asyncio.wait_for(
            reads.get(ASSETS, reads.token("user", "alice"), params={"source": str(source)}), 5
        )
        assert quick.status_code == 200
        assert not slow.done()
        mapping.release.set()
        assert (await asyncio.wait_for(slow, 5)).status_code == 200


async def test_without_an_authenticator_every_read_is_401_and_borrows_nothing(
    db_url: str,
) -> None:
    factory = CountingFactory(connections_to(db_url))
    reads = reads_app(Settings(), mapping=MAPPING, connections=factory)
    reads.configure(authenticator=None)
    token = reads.token("user", "alice")
    for path in (ASSET.format(NEVER), f"{ASSETS}?source={NEVER}"):
        response = await reads.get(path, token)
        assert response.status_code == 401
        assert response.content == UNAUTHORIZED_BODY
    assert factory.borrowed == 0


async def test_the_refusal_precedence_is_unchanged(db_url: str, aconn: AConn) -> None:
    """401 before 400 before 403 and 503, through read_in_run as through resolve."""
    harness = build(db_url)
    reads = reads_app(Settings(), mapping=MAPPING, connections=connections_to(db_url))
    path = ASSET.format(NEVER)
    bad = await reads.get(path, "never-issued", sources="not-a-uuid")
    assert bad.status_code == 401
    malformed = await reads.get(path, reads.token("service", "nobody"), sources="not-a-uuid")
    assert malformed.status_code == 400
    unknown = await reads.get(path, reads.token("service", "nobody"))
    assert unknown.status_code == 403
    assert (await harness.get(harness.service_token("nobody"))).status_code == 403
    mapping_down = FakeMappingProvider()
    mapping_down.fail()
    reads.configure(mapping_provider=mapping_down)
    assert (await reads.get(path, reads.token("user", "alice"))).status_code == 503
    reads.configure(mapping_provider=MAPPING)
    assert (await reads.get(path, reads.token("user", "alice"))).content == NOT_FOUND_BODY


async def test_scope_in_refusals_have_no_context(db_url: str) -> None:
    fake = FakeAuthenticator()
    config = RunIdentityConfig(fake, MAPPING, connections_to(db_url))
    run = await authenticate_run(config, [f"Bearer {fake.issue('service', 'nobody', HOUR)}"], [])
    async with config.connections() as conn, snapshot(conn, statement_timeout_ms=10_000):
        with pytest.raises(HTTPException) as raised:
            await scope_in(conn, run)
    assert raised.value.status_code == 403
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
