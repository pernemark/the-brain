"""``read_in_run``, the pool and the fixed answers (M10-1 criteria 1, 4, 5, 7 and 13).

Real PostgreSQL, the fake identity adapters and the test-only routes of
``tests.api.read_support``. Stand-in connections are delegating proxies around real ones, said so
where they are defined. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import httpx
import psycopg
import pytest
from fastapi import HTTPException, Request, Response

from brain.api import refusals
from brain.api.app import create_app
from brain.api.run_identity import ConnectionFactory, RunIdentityConfig
from brain.api.run_reads import ReadSettings, RunSnapshot, read_in_run
from brain.api.snapshot import Connection
from brain.config import Settings
from brain.permissions import evaluator
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.read_support import (
    ASSET,
    ASSETS,
    CANARY,
    INVALID_REQUEST_BODY,
    NOT_FOUND_BODY,
    RAISE,
    TWICE,
    Reads,
    pool_settings,
    query_text,
    reads_app,
)
from tests.api.run_support import (
    FORBIDDEN_BODY,
    INVALID_SOURCES_BODY,
    REQUEST_ID,
    TEAM_A,
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    AConn,
    build,
    connections_to,
    new_service,
    new_source,
    raw,
    set_enabled,
)

pytestmark = pytest.mark.anyio

NEVER = "00000000-0000-4000-8000-00000000dead"
MAPPING = FakeMappingProvider(members={"alice": ["team-a"]}, groups={"team-a": [TEAM_A]})


def plain(url: str, **kwargs: Any) -> Reads:
    return reads_app(Settings(), mapping=MAPPING, connections=connections_to(url), **kwargs)


def assert_fixed(response: httpx.Response, status: int, body: bytes) -> None:
    assert response.status_code == status
    assert response.content == body
    expected = {"cache-control", "content-length", "content-type", "x-request-id"}
    if status == 401:
        expected.add("www-authenticate")
        assert response.headers["www-authenticate"] == "Bearer"
    assert set(response.headers.keys()) == expected
    assert response.headers["cache-control"] == "no-store"


def assert_identical(responses: list[httpx.Response]) -> None:
    first = raw(responses[0])
    for response in responses[1:]:
        assert raw(response) == first


@asynccontextmanager
async def unreachable() -> AsyncIterator[Connection]:
    raise psycopg.OperationalError(CANARY)
    yield  # pragma: no cover


# --- criterion 1: one body and one header set per answer ----------------------------------------


def test_refusals_are_fixed() -> None:
    for status, detail in [
        (400, refusals.INVALID_SOURCES),
        (401, refusals.INVALID_CREDENTIALS),
        (403, refusals.FORBIDDEN),
        (404, refusals.NOT_FOUND),
        (503, refusals.UNAVAILABLE),
    ]:
        made = refusals.refusal(status)
        assert (made.status_code, made.detail) == (status, detail)
        assert made.headers is not None
        assert made.headers["Cache-Control"] == "no-store"
        assert ("WWW-Authenticate" in made.headers) == (status == 401)
        assert refusals.refusal(status).headers == made.headers
    found = refusals.not_found()
    assert (found.status_code, found.detail, found.headers) == (
        404,
        "not_found",
        {"Cache-Control": "no-store"},
    )
    invalid = refusals.invalid_request()
    assert (invalid.status_code, invalid.detail) == (400, "invalid_request")
    assert invalid.headers == {"Cache-Control": "no-store"}


async def test_every_reason_for_one_status_is_byte_identical(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "off", [source], enabled=False)
    reads = plain(db_url)
    path = ASSET.format(NEVER)
    user = reads.token("user", "alice")
    unauthorized = [
        await reads.get(path),
        await reads.get(path, "never-issued"),
        await reads.get(path, headers=[("Authorization", "Basic abc")]),
    ]
    invalid_sources = [
        await reads.get(path, user, sources="not-a-uuid"),
        await reads.get(path, user, sources=f"{source},{source}x"),
    ]
    forbidden = [
        await reads.get(path, reads.token("service", "unknown")),
        await reads.get(path, reads.token("service", "off")),
    ]
    not_found = [
        await reads.get(path, user),
        await reads.get(ASSET.format("not-a-uuid"), user),
        await reads.get(f"{ASSETS}?source=not-a-uuid", user),
    ]
    invalid_request = [
        await reads.get(f"{ASSETS}?source={source}&limit=x", user),
        await reads.get(ASSETS, user),
    ]
    down = FakeMappingProvider()
    down.fail()
    reads.configure(mapping_provider=down)
    unavailable = [await reads.get(path, user)]
    reads.configure(mapping_provider=MAPPING)
    unavailable.append(await reads.get(f"{ASSETS}?source={source}&limit=0", user))
    unavailable.append(await reads.get(RAISE, user))
    reads.configure(connections=unreachable)
    unavailable.append(await reads.get(path, user))
    for group, status, body in [
        (unauthorized, 401, UNAUTHORIZED_BODY),
        (invalid_sources, 400, INVALID_SOURCES_BODY),
        (forbidden, 403, FORBIDDEN_BODY),
        (not_found, 404, NOT_FOUND_BODY),
        (invalid_request, 400, INVALID_REQUEST_BODY),
        (unavailable, 503, UNAVAILABLE_BODY),
    ]:
        assert_fixed(group[0], status, body)
        assert_identical(group)


async def test_a_successful_read_is_not_stored(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    reads = plain(db_url)
    response = await reads.get(ASSETS, reads.token("user", "alice"), params={"source": str(source)})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


# --- criterion 4: the read helper ---------------------------------------------------------------


def test_create_app_installs_the_read_settings() -> None:
    settings = Settings(permission_freshness_seconds=1234, permission_cache_seconds=7)
    app = create_app(settings, {})
    installed = app.state.run_reads
    assert type(installed) is ReadSettings
    assert installed.freshness == evaluator.freshness_from_settings(settings)
    assert installed.cache._max.total_seconds() == 7
    assert repr(installed) == "<ReadSettings>"
    assert create_app(settings, {}).state.run_reads.cache is not installed.cache


class Recorder:
    """A delegating proxy around a real connection: after every statement but ``SET TRANSACTION``
    it records the backend pid, the transaction's start and the statement's first words."""

    def __init__(self, inner: Connection, log: list[tuple[Any, ...]]) -> None:
        self._inner = inner
        self._log = log

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        cursor = await self._inner.execute(query, params)
        text = query_text(query)
        if not text.startswith(b"SET TRANSACTION"):
            rows = await (await self._inner.execute(b"SELECT pg_backend_pid(), now()")).fetchall()
            self._log.append((*rows[0], text[:60]))
        return cursor


def recording(inner: ConnectionFactory, log: list[tuple[Any, ...]]) -> ConnectionFactory:
    @asynccontextmanager
    async def connect() -> AsyncIterator[Connection]:
        async with inner() as conn:
            yield cast(Connection, Recorder(conn, log))

    return connect


@pytest.mark.parametrize("kind", ["service", "user"])
async def test_identity_entitlement_and_reads_share_one_backend_and_transaction(
    db_url: str, aconn: AConn, tmp_path: Path, kind: str
) -> None:
    source = await new_source(aconn)
    await new_service(aconn, "indexer", [source])
    reads = reads_app(pool_settings(db_url, tmp_path), mapping=MAPPING)
    log: list[tuple[Any, ...]] = []
    reads.configure(connections=recording(reads.config.connections, log))
    token = reads.token(kind, "indexer" if kind == "service" else "alice")
    async with reads.app.router.lifespan_context(reads.app):
        response = await reads.get(ASSETS, token, params={"source": str(source)})
    assert response.status_code == 200
    body = response.json()
    assert (body["xact"], body["isolation"], body["read_only"]) == (None, "repeatable read", "on")
    statements = b" ".join(entry[2] for entry in log)
    if kind == "service":
        assert b"FROM service_identity" in statements
    assert b"FROM sources WHERE enabled" in statements
    assert b"FROM assets a" in statements
    assert {entry[0] for entry in log} == {body["pid"]}
    assert len({entry[1] for entry in log}) == 1  # one transaction: one start time


async def test_run_snapshot_repr_holds_no_identity(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    reads = plain(db_url)
    reprs: list[str] = []

    async def read(run: RunSnapshot) -> None:
        reprs.append(repr(run))
        reprs.append(repr(run.context))

    request = _request(reads, reads.token("user", "alice"), sources=[str(source)])
    await read_in_run(request, Response(), read)
    assert reprs[0] == "<RunSnapshot>"
    for text in reprs:
        assert "alice" not in text
        assert TEAM_A not in text
        assert str(source) not in text


# --- criterion 5: the pool ----------------------------------------------------------------------


async def test_runs_share_the_pooled_connection(db_url: str, aconn: AConn, tmp_path: Path) -> None:
    source = await new_source(aconn)
    reads = reads_app(pool_settings(db_url, tmp_path), mapping=MAPPING)
    params = {"source": str(source)}
    token = reads.token("user", "alice")
    before = await reads.get(ASSETS, token, params=params)
    assert_fixed(before, 503, UNAVAILABLE_BODY)
    async with reads.app.router.lifespan_context(reads.app):
        first = await reads.get(ASSETS, token, params=params)
        second = await reads.get(ASSETS, token, params=params)
    assert first.status_code == second.status_code == 200
    assert first.json()["pid"] == second.json()["pid"]
    after = await reads.get(ASSETS, token, params=params)
    assert_identical([before, after])


async def test_building_the_app_reads_no_secret(tmp_path: Path) -> None:
    settings = Settings(secrets_dir=tmp_path / "missing")
    app = create_app(settings, {})
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/readyz")).json() == {"status": "ok", "checks": {}}


async def test_a_missing_secret_leaves_the_pool_closed_and_runs_503(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    reads = reads_app(Settings(secrets_dir=tmp_path / "missing"), mapping=MAPPING)
    async with reads.app.router.lifespan_context(reads.app):
        assert (await reads.get("/healthz")).status_code == 200
        response = await reads.get(ASSET.format(NEVER), reads.token("user", "alice"))
    assert_fixed(response, 503, UNAVAILABLE_BODY)
    assert all(record.exc_info is None for record in caplog.records)


# --- criterion 7: errors ------------------------------------------------------------------------


class FailingCatalog:
    """A delegating proxy around a real connection whose catalog statements fail with the
    canary in the driver's text."""

    def __init__(self, inner: Connection) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if b"FROM assets a" in query_text(query):
            raise psycopg.errors.InternalError(f"server said {CANARY}")
        return await self._inner.execute(query, params)


def wrapped(inner: ConnectionFactory, proxy: Callable[[Connection], Any]) -> ConnectionFactory:
    @asynccontextmanager
    async def connect() -> AsyncIterator[Connection]:
        async with inner() as conn:
            yield cast(Connection, proxy(conn))

    return connect


class SettingsLiar:
    """A delegating proxy whose snapshot settings read answers ``read committed``."""

    def __init__(self, inner: Connection) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if b"current_setting('transaction_isolation')" in query_text(query):
            return await self._inner.execute(b"SELECT 'read committed', 'on'")
        return await self._inner.execute(query, params)


def busy(url: str) -> ConnectionFactory:
    """Non-autocommit connections already inside a transaction (``INTRANS``)."""

    @asynccontextmanager
    async def connect() -> AsyncIterator[Connection]:
        async with await psycopg.AsyncConnection.connect(url) as conn:
            await conn.execute(b"SELECT 1")
            yield conn

    return connect


def assert_no_canary(response: httpx.Response, caplog: pytest.LogCaptureFixture) -> None:
    assert CANARY.encode() not in response.content
    assert all(CANARY not in f"{k}: {v}" for k, v in response.headers.items())
    for record in caplog.records:
        assert record.exc_info is None
        assert CANARY not in repr(record.__dict__)
        assert CANARY not in record.getMessage()


async def test_every_failure_in_the_run_is_one_503(
    db_url: str, aconn: AConn, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    source = await new_source(aconn)
    params = {"source": str(source)}
    reads = plain(db_url)
    token = reads.token("user", "alice")
    good = await reads.get(ASSETS, token, params=params)
    assert good.status_code == 200
    answers: list[httpx.Response] = []
    for factory in [
        wrapped(connections_to(db_url), FailingCatalog),
        wrapped(connections_to(db_url), SettingsLiar),
        busy(db_url),
    ]:
        reads.configure(connections=factory)
        answers.append(await reads.get(ASSETS, token, params=params))
    reads.configure(connections=connections_to(db_url))
    answers.append(await reads.get(RAISE, token))
    answers.append(await reads.get(ASSETS, token, params={**params, "limit": "0"}))
    # The pool: its single connection held by a request parked inside its read.
    pooled = reads_app(
        pool_settings(db_url, tmp_path, database_connect_timeout=0.1), mapping=MAPPING
    )
    release, parked = asyncio.Event(), asyncio.Event()

    async def gate() -> None:
        parked.set()
        await release.wait()

    pooled.gate = gate
    async with pooled.app.router.lifespan_context(pooled.app):
        holder = asyncio.create_task(
            pooled.get(TWICE.format(NEVER), pooled.token("user", "alice"), params=params)
        )
        await asyncio.wait_for(parked.wait(), 5)
        answers.append(await pooled.get(ASSETS, pooled.token("user", "alice"), params=params))
        release.set()
        assert (await holder).status_code == 200
    assert_fixed(answers[0], 503, UNAVAILABLE_BODY)
    assert_identical(answers)
    for response in answers:
        assert_no_canary(response, caplog)
    errors = [r.__dict__["fields"]["error"] for r in caplog.records if r.name.endswith("run_reads")]
    assert errors == [
        "InternalError",
        "SnapshotUnavailable",
        "SnapshotUnavailable",
        "HTTPException",
        "ValueError",
        "PoolTimeout",
    ]


def _request(reads: Reads, token: str | None, sources: list[str] | None = None) -> Request:
    headers = [] if token is None else [(b"authorization", f"Bearer {token}".encode())]
    headers += [(b"x-brain-sources", value.encode()) for value in sources or []]
    scope = {"type": "http", "app": reads.app, "headers": headers, "method": "GET", "path": "/"}
    return Request(scope)


async def test_a_read_that_raises_gives_a_503_without_context(db_url: str) -> None:
    reads = plain(db_url)

    async def read(run: RunSnapshot) -> None:
        raise HTTPException(404, f"missing {CANARY}")

    response = Response()
    with pytest.raises(HTTPException) as raised:
        await read_in_run(_request(reads, reads.token("user", "alice")), response, read)
    assert (raised.value.status_code, raised.value.detail) == (503, "unavailable")
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None

    async def catalog(run: RunSnapshot) -> None:
        await run.conn.execute(b"SELECT * FROM no_such_table")

    with pytest.raises(HTTPException) as failed:
        await read_in_run(_request(reads, reads.token("user", "alice")), response, catalog)
    assert failed.value.status_code == 503
    assert failed.value.__cause__ is None
    assert failed.value.__context__ is None


async def test_reads_that_end_the_snapshot_early_are_503(db_url: str) -> None:
    reads = plain(db_url)
    for end in ("commit", "rollback"):

        async def read(run: RunSnapshot, end: str = end) -> None:
            await getattr(run.conn, end)()

        with pytest.raises(HTTPException) as raised:
            await read_in_run(_request(reads, reads.token("user", "alice")), Response(), read)
        assert raised.value.status_code == 503


async def test_validation_errors_are_one_400_without_the_input(
    db_url: str, aconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    source = await new_source(aconn)
    reads = plain(db_url)
    response = await reads.get(
        ASSETS, reads.token("user", "alice"), params={"source": str(source), "limit": CANARY}
    )
    assert_fixed(response, 400, INVALID_REQUEST_BODY)
    assert_no_canary(response, caplog)
    assert reads.authenticator.calls == 0  # refused before the run


# --- criterion 13: carried notes ----------------------------------------------------------------


async def test_upper_and_lower_case_ids_answer_identically(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    reads = plain(db_url)
    token = reads.token("user", "alice")
    lower, upper = str(source), str(source).upper()
    answers = [
        await reads.get(ASSETS, token, sources=lower, params={"source": lower}),
        await reads.get(ASSETS, token, sources=upper, params={"source": upper}),
    ]
    assert answers[0].json()["counts"] == answers[1].json()["counts"]
    assert [r.json()["assets"] for r in answers] == [[], []]
    assert reads.seen[0] == reads.seen[1]
    assert reads.seen[0].scope.sources == frozenset({source})
    missing = [await reads.get(ASSET.format(i), token) for i in (NEVER, NEVER.upper())]
    assert_identical(missing)
    harness = build(db_url)
    by_case = [await harness.get(harness.user_token(), sources=s) for s in (lower, upper)]
    assert_identical(by_case)
    assert harness.seen[0] == harness.seen[1]


class LookAlike:
    """An object with every field of the real configuration, but not of its type."""

    def __init__(self, real: Any) -> None:
        for name, value in vars(real).items():
            setattr(self, name, value)


async def test_a_configuration_not_exactly_of_its_type_is_503(db_url: str, aconn: AConn) -> None:
    source = await new_source(aconn)
    reads = plain(db_url)
    harness = build(db_url)
    token = reads.token("user", "alice")
    path = f"{ASSETS}?source={source}"
    assert (await reads.get(path, token)).status_code == 200

    @dataclasses.dataclass(frozen=True)
    class SubConfig(RunIdentityConfig):
        pass

    @dataclasses.dataclass(frozen=True)
    class SubSettings(ReadSettings):
        pass

    config, settings = reads.config, reads.app.state.run_reads
    answers: list[httpx.Response] = []
    for wrong in (SubConfig(**vars(config)), LookAlike(config), None):
        reads.app.state.run_identity = wrong
        answers.append(await reads.get(path, token))
        harness.app.state.run_identity = wrong
        answers.append(await harness.get(harness.user_token()))
    reads.app.state.run_identity = config
    for wrong_settings in (SubSettings(**vars(settings)), LookAlike(settings), None):
        reads.app.state.run_reads = wrong_settings
        answers.append(await reads.get(path, token))
    assert_fixed(answers[0], 503, UNAVAILABLE_BODY)
    assert_identical(answers)
    assert reads.authenticator.calls == 1  # only the first, configured request authenticated


async def test_the_request_id_is_the_only_header_echoed(db_url: str) -> None:
    reads = plain(db_url)
    response = await reads.get(ASSET.format(NEVER), reads.token("user", "alice"))
    assert response.headers["x-request-id"] == REQUEST_ID


async def test_disabled_and_never_existing_sources_list_identically(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    on, off = await new_source(aconn), await new_source(aconn)
    await set_enabled(aconn, off, False)
    reads = reads_app(pool_settings(db_url, tmp_path), mapping=MAPPING)
    token = reads.token("user", "alice")
    async with reads.app.router.lifespan_context(reads.app):
        answers = [
            await reads.get(ASSETS, token, params={"source": str(off)}),
            await reads.get(ASSETS, token, params={"source": NEVER}),
            await reads.get(ASSETS, token, sources=str(on), params={"source": str(off)}),
        ]
    assert answers[0].status_code == 200
    assert answers[0].json()["assets"] == []
    assert_identical(answers)
