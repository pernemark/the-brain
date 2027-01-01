"""The run's hold bound (M12-10 criterion 8): a run that goes over ``api_run_timeout_seconds`` is a
503, counted, and gives its connection back clean. Real PostgreSQL; synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.api.run_reads import RunSnapshot
from brain.api.snapshot import (
    Connection,
    SnapshotUnavailable,
    shown,
    snapshot,
    timeout_ms,
)
from brain.config import Settings
from tests.api.limit_support import READ, RUN, Limited, fields, limited
from tests.api.read_support import pool_settings, query_text
from tests.api.run_support import UNAVAILABLE_BODY, AConn, new_source

pytestmark = pytest.mark.anyio

RUN_TIMEOUTS = "brain_api_run_timeouts_total"
TIMED_OUT = {"TimeoutError", "QueryCanceled"}
MARGIN = 1.5  # seconds of scheduling slack on top of a bound
# The setting's lower bound, set directly; no test lowers the hold bound below it.
BOUND = Settings(api_run_timeout_seconds=1)


async def bounded[T](answer: Awaitable[T]) -> T:
    """``answer``, failing the test (not hanging it) if the hold bound did not end the run."""
    return await asyncio.wait_for(answer, 1 + 2 * MARGIN)


@pytest.fixture(autouse=True)
def warnings_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)


def timeouts(harness: Limited) -> float:
    return sum(harness.counted(RUN_TIMEOUTS).values())


def unavailable(caplog: pytest.LogCaptureFixture, message: str) -> list[str]:
    return [fields(r)["error"] for r in caplog.records if r.getMessage() == message]


async def sleeping(run: RunSnapshot) -> None:
    await run.conn.execute("SELECT pg_sleep(5)")


async def hanging(run: RunSnapshot) -> None:
    await asyncio.Event().wait()


async def _kind_of(run: RunSnapshot) -> dict[str, Any]:
    return {"kind": run.context.subject.kind}


async def settings_of(conn: Connection) -> tuple[str, str]:
    cursor = await conn.execute("SELECT current_setting('statement_timeout'), pg_backend_pid()")
    row = await cursor.fetchone()
    assert row is not None
    return str(row[0]), str(row[1])


async def sleepers(aconn: AConn) -> int:
    cursor = await aconn.execute(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE query LIKE 'SELECT pg_sleep(5)%' AND state = 'active' AND pid <> pg_backend_pid()"
    )
    row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


async def test_a_run_over_the_bound_is_503_counted_and_hands_back_a_clean_connection(
    db_url: str, aconn: AConn, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await new_source(aconn)
    settings = pool_settings(db_url, tmp_path, api_run_timeout_seconds=1)
    harness = limited(db_url, settings, pooled=True)
    assert harness.config.run_timeout == 1
    token = harness.user_token()
    async with harness.app.router.lifespan_context(harness.app):
        async with harness.connections() as conn:
            before = await settings_of(conn)
        harness.read = sleeping
        started = time.monotonic()
        response = await bounded(harness.get(READ, token))
        elapsed = time.monotonic() - started
        assert response.status_code == 503
        assert response.content == UNAVAILABLE_BODY
        assert elapsed < 1 + MARGIN
        assert set(unavailable(caplog, "run read unavailable")) <= TIMED_OUT
        assert len(unavailable(caplog, "run read unavailable")) == 1
        assert timeouts(harness) == 1
        # The pool of one hands out the same backend, outside any snapshot, as it was before.
        async with harness.connections() as conn:
            assert conn.info.transaction_status == TransactionStatus.IDLE
            assert await settings_of(conn) == before
        assert await sleepers(aconn) == 0
        harness.read = _kind_of  # an ordinary read again
        harness.configure(run_timeout=30.0)  # only the run above is to end at its bound
        assert (await harness.get(READ, token)).json() == {"kind": "user"}
    assert before[0] == "0"
    assert timeouts(harness) == 1


async def test_a_read_that_never_answers_is_503_within_the_bound(
    db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    harness = limited(db_url, BOUND)
    harness.read = hanging
    started = time.monotonic()
    response = await bounded(harness.get(READ, harness.user_token()))
    assert time.monotonic() - started < 1 + MARGIN
    assert response.status_code == 503
    assert response.content == UNAVAILABLE_BODY
    assert unavailable(caplog, "run read unavailable") == ["TimeoutError"]
    assert timeouts(harness) == 1
    assert harness.connections.open == 0


async def test_a_read_inside_the_bound_is_unaffected(db_url: str) -> None:
    harness = limited(db_url, Settings(api_run_timeout_seconds=10))

    async def short(run: RunSnapshot) -> dict[str, str]:
        await run.conn.execute("SELECT pg_sleep(0.1)")
        return {"slept": "yes"}

    harness.read = short
    response = await harness.get(READ, harness.user_token())
    assert response.status_code == 200
    assert response.json() == {"slept": "yes"}
    assert timeouts(harness) == 0


class Stalling:
    """A delegating proxy around a real connection: the snapshot's own statements run, any other
    statement (the scope's) never answers."""

    def __init__(self, inner: Connection) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        text = query_text(query)
        if text.startswith(b"SET ") or b"current_setting('transaction_isolation')" in text:
            return await self._inner.execute(query, params)
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def stalling(harness: Limited) -> None:
    inner = harness.connections

    @asynccontextmanager
    async def factory() -> AsyncIterator[Connection]:
        async with inner() as conn:
            yield cast(Connection, Stalling(conn))

    harness.configure(connections=factory)


@pytest.mark.parametrize("path", [RUN, READ])
async def test_a_scope_that_never_answers_is_503_within_the_bound(
    db_url: str, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    harness = limited(db_url, BOUND)
    stalling(harness)
    started = time.monotonic()
    response = await bounded(harness.get(path, harness.user_token()))
    assert time.monotonic() - started < 1 + MARGIN
    assert response.status_code == 503
    assert response.content == UNAVAILABLE_BODY
    message = "run identity unavailable" if path == RUN else "run read unavailable"
    assert unavailable(caplog, message) == ["TimeoutError"]
    assert timeouts(harness) == 1
    assert harness.connections.open == 0


@pytest.mark.parametrize("path", [RUN, READ])
async def test_a_borrow_that_never_answers_is_503_within_the_bound(db_url: str, path: str) -> None:
    harness = limited(db_url, BOUND)

    @asynccontextmanager
    async def never() -> AsyncIterator[Connection]:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")
        yield

    harness.configure(connections=never)
    started = time.monotonic()
    response = await bounded(harness.get(path, harness.user_token()))
    assert time.monotonic() - started < 1 + MARGIN
    assert response.status_code == 503
    assert timeouts(harness) == 1


async def test_the_server_bounds_every_statement_of_the_snapshot(db_url: str) -> None:
    async with await psycopg.AsyncConnection.connect(db_url) as conn:
        before = await settings_of(conn)
        await conn.rollback()
        started = time.monotonic()
        with pytest.raises(psycopg.errors.QueryCanceled):
            async with snapshot(conn, statement_timeout_ms=1000):
                await conn.execute("SELECT pg_sleep(5)")
        assert time.monotonic() - started < 1 + MARGIN
        assert conn.info.transaction_status == TransactionStatus.IDLE
        assert await settings_of(conn) == before  # SET LOCAL ended with the transaction


class TimeoutIgnored:
    """A delegating proxy around a real connection that drops the ``statement_timeout`` setting:
    the snapshot's read-back must refuse it."""

    def __init__(self, inner: Connection) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if b"statement_timeout =" in query_text(query):
            return await self._inner.execute(b"SELECT 1")
        return await self._inner.execute(query, params)


async def test_a_bound_that_did_not_take_is_refused(aconn: AConn) -> None:
    liar = cast(Connection, TimeoutIgnored(aconn))
    with pytest.raises(SnapshotUnavailable) as raised:
        async with snapshot(liar, statement_timeout_ms=1000):
            pytest.fail("a snapshot without its bound")
    assert str(raised.value) == "the transaction is not a read-only snapshot"
    assert aconn.info.transaction_status == TransactionStatus.IDLE


@pytest.mark.parametrize("bound", [0, -1, 300_001, True, 1.5, "1000", None])
async def test_an_invalid_bound_is_refused_before_anything_is_sent(
    aconn: AConn, bound: Any
) -> None:
    with pytest.raises(SnapshotUnavailable) as raised:
        async with snapshot(aconn, statement_timeout_ms=bound):
            pytest.fail("an invalid bound")
    assert str(raised.value) == "the statement time-out is not a valid bound"


@pytest.mark.parametrize(
    "milliseconds", [1, 999, 1000, 1001, 1500, 59_000, 60_000, 90_000, 120_000, 300_000]
)
async def test_shown_matches_postgresql(aconn: AConn, milliseconds: int) -> None:
    async with aconn.transaction(force_rollback=True):
        await aconn.execute(b"SET LOCAL statement_timeout = %d" % milliseconds)
        cursor = await aconn.execute("SELECT current_setting('statement_timeout')")
        row = await cursor.fetchone()
    assert row is not None
    assert row[0] == shown(milliseconds)


@pytest.mark.parametrize(
    ("seconds", "milliseconds"),
    [(1, 1000), (1.1, 1100), (0.3, 300), (10.0005, 10_001), (300, 300_000)],
)
def test_the_bound_in_milliseconds(seconds: float, milliseconds: int) -> None:
    assert timeout_ms(seconds) == milliseconds
