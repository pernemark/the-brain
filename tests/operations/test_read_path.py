"""The read path of a scrape (M12-1 criterion 6, decision 4). Real PostgreSQL.

The operator check and every metric query run on one backend, in one ``REPEATABLE READ READ
ONLY`` transaction bounded by ``statement_timeout``; the connection is left idle and unchanged; a
query over the bound is the fixed 503 and the pool recovers; a connection that is not idle is
refused; a disable committed after the snapshot is taken is not seen until the next scrape.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool

from brain.operations import read_snapshot
from tests.operations.support import (
    UNAVAILABLE_BODY,
    AConn,
    CountingConnections,
    build,
    operator,
    source,
)

pytestmark = pytest.mark.anyio

PROBE = (
    "SELECT pg_backend_pid(), now(), current_setting('transaction_isolation'),"
    " current_setting('transaction_read_only'), current_setting('statement_timeout')"
)


class Recorder:
    """A delegating proxy over the scrape's connection (a test device, not production code).

    Before each statement of the scrape it runs :data:`PROBE` on the same connection and keeps the
    answer, with the statement's text, so the test can read back where and how each one ran."""

    def __init__(self, inner: AConn) -> None:
        self._inner = inner
        self.seen: list[tuple[str, tuple[Any, ...]]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        if not text.startswith("SET "):
            cursor = await self._inner.execute(PROBE)
            row = await cursor.fetchone()
            assert row is not None
            self.seen.append((text, tuple(row)))
        else:
            self.seen.append((text, ()))
        return await self._inner.execute(query, params)


async def test_check_and_queries_share_one_bounded_read_only_snapshot(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    await source(aconn, "web", "synthetic-a")
    recorders: list[Recorder] = []

    def wrap(conn: AConn) -> Recorder:
        recorders.append(Recorder(conn))
        return recorders[-1]

    harness = build(db_url, connections=CountingConnections(db_url, wrap=wrap))
    assert (await harness.get(harness.token())).status_code == 200
    [recorder] = recorders
    probed = [row for text, row in recorder.seen if row]
    texts = [text for text, _ in recorder.seen]
    assert any("service_identities" in text for text in texts)
    assert any("FROM sync_runs" in text for text in texts)
    assert any("FROM jobs" in text for text in texts)
    assert len({row[0] for row in probed}) == 1  # one backend
    assert len({row[1] for row in probed}) == 1  # one transaction (its start time)
    assert {row[2:] for row in probed} == {("repeatable read", "on", "10s")}
    # The bound is set for the transaction only.
    assert "SET LOCAL statement_timeout = 10000" in texts


async def test_the_connection_is_idle_and_unchanged_after(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    async with await psycopg.AsyncConnection.connect(db_url) as conn:
        before = await (await conn.execute("SHOW statement_timeout")).fetchone()
        await conn.rollback()

        @asynccontextmanager
        async def same() -> AsyncIterator[AConn]:
            yield conn

        harness = build(db_url, connections=same, operator_timeout_seconds=3)
        for _ in range(2):
            assert (await harness.get(harness.token())).status_code == 200
            assert conn.info.transaction_status == TransactionStatus.IDLE
        after = await (await conn.execute("SHOW statement_timeout")).fetchone()
        assert before == after == ("0",)
        assert (conn.autocommit, conn.isolation_level, conn.read_only) == (False, None, None)


class Sleeper:
    def __init__(self, inner: AConn) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if "FROM jobs" in str(query):
            await self._inner.execute("SELECT pg_sleep(5)")
        return await self._inner.execute(query, params)


async def test_a_query_over_the_bound_is_503_and_the_pool_recovers(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    async with AsyncConnectionPool(db_url, min_size=1, max_size=1, open=False) as pool:
        slow = [True]

        @asynccontextmanager
        async def borrow() -> AsyncIterator[Any]:
            async with pool.connection() as conn:
                yield Sleeper(conn) if slow[0] else conn

        harness = build(db_url, connections=borrow, operator_timeout_seconds=1)
        started = time.monotonic()
        response = await harness.get(harness.token())
        elapsed = time.monotonic() - started
        assert response.status_code == 503
        assert response.content == UNAVAILABLE_BODY
        assert elapsed < 1 + 1.5  # the bound plus a margin for the CI runner
        slow[0] = False
        assert (await harness.get(harness.token())).status_code == 200


async def test_a_connection_that_is_not_idle_is_refused(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    async with await psycopg.AsyncConnection.connect(db_url) as conn:
        await conn.execute("SELECT 1")  # opens a transaction (not autocommit)

        @asynccontextmanager
        async def busy() -> AsyncIterator[AConn]:
            yield conn

        harness = build(db_url, connections=busy)
        response = await harness.get(harness.token())
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert conn.info.transaction_status == TransactionStatus.INTRANS  # left alone


async def test_the_snapshot_sends_nothing_on_a_connection_that_is_not_idle(db_url: str) -> None:
    # The guard itself: refused with its fixed text before any statement or savepoint.
    async with await psycopg.AsyncConnection.connect(db_url) as conn:
        await conn.execute("SELECT 1")  # opens a transaction (not autocommit)
        recorder = Recorder(conn)
        proxy: Any = recorder
        with pytest.raises(read_snapshot.SnapshotUnavailable) as refused:
            async with read_snapshot.read_snapshot(proxy, timeout_seconds=5):
                raise AssertionError("unreachable")
        assert str(refused.value) == "the connection is not idle"
        assert recorder.seen == []
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        cursor = await conn.execute("SELECT current_setting('transaction_isolation')")
        assert await cursor.fetchone() == ("read committed",)  # nothing was set


class DisableAfterSnapshot:
    """Commits a disable of the operator on another connection after the snapshot is taken,
    just before the operator check reads the identity."""

    def __init__(self, inner: AConn, other: AConn) -> None:
        self._inner = inner
        self._other = other

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if "service_identities" in str(query):
            await self._other.execute("UPDATE service_identities SET enabled = false")
        return await self._inner.execute(query, params)


async def test_a_disable_after_the_snapshot_is_seen_by_the_next_scrape_only(
    db_url: str, aconn: AConn
) -> None:
    await operator(aconn)
    first = build(
        db_url,
        connections=CountingConnections(
            db_url, wrap=lambda conn: DisableAfterSnapshot(conn, aconn)
        ),
    )
    assert (await first.get(first.token())).status_code == 200
    second = build(db_url, fake=first.fake)
    assert (await second.get(first.token())).status_code == 403


@pytest.mark.parametrize("bound", [0, 121, 1.5, True])
async def test_an_invalid_bound_is_refused_before_any_statement(db_url: str, bound: Any) -> None:
    async with await psycopg.AsyncConnection.connect(db_url) as conn:
        with pytest.raises(read_snapshot.SnapshotUnavailable):
            async with read_snapshot.read_snapshot(conn, timeout_seconds=bound):
                pass
        assert conn.info.transaction_status == TransactionStatus.IDLE


@pytest.mark.parametrize(
    ("seconds", "shown"), [(1, "1s"), (10, "10s"), (60, "1min"), (90, "90s"), (120, "2min")]
)
async def test_each_bound_reads_back(db_url: str, seconds: int, shown: str) -> None:
    async with await psycopg.AsyncConnection.connect(db_url) as conn:
        async with read_snapshot.read_snapshot(conn, timeout_seconds=seconds) as inside:
            row = await (await inside.execute("SHOW statement_timeout")).fetchone()
        assert row == (shown,)
