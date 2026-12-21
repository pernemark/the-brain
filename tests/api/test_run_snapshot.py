"""One ``REPEATABLE READ READ ONLY`` snapshot (M10-1 criterion 3), real PostgreSQL.

Every case runs on an autocommit connection (as ``tests.api.run_support.connections_to`` gives)
and on a non-autocommit one (as the pool gives). Synthetic data only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import psycopg
import pytest
from psycopg import errors
from psycopg.pq import TransactionStatus

from brain.api.snapshot import Connection, SnapshotUnavailable, snapshot
from tests.api.read_support import query_text

pytestmark = pytest.mark.anyio

KINDS = [True, False]
# The hold bound every snapshot takes (M12-10 decision 7): 10 s, shown by PostgreSQL as ``10s``.
BOUND_MS = 10_000


@asynccontextmanager
async def opened(url: str, autocommit: bool) -> AsyncIterator[Connection]:
    async with await psycopg.AsyncConnection.connect(url, autocommit=autocommit) as conn:
        yield conn


async def one(conn: Connection, query: str) -> Any:
    cursor = await conn.execute(query.encode())
    row = await cursor.fetchone()
    assert row is not None
    return row[0]


def attributes(conn: Connection) -> tuple[Any, ...]:
    return (conn.isolation_level, conn.read_only, conn.autocommit)


async def server_default(url: str) -> str:
    async with opened(url, True) as conn:
        return str(await one(conn, "SHOW transaction_isolation"))


@pytest.mark.parametrize("autocommit", KINDS)
async def test_inside_is_a_read_only_repeatable_read_snapshot(
    db_url: str, autocommit: bool
) -> None:
    default = await server_default(db_url)
    async with opened(db_url, autocommit) as conn:
        before = attributes(conn)
        async with snapshot(conn, statement_timeout_ms=BOUND_MS) as inside:
            assert inside is conn
            assert await one(conn, "SELECT current_setting('transaction_isolation')") == (
                "repeatable read"
            )
            assert await one(conn, "SELECT current_setting('transaction_read_only')") == "on"
            await one(conn, "SELECT count(*) FROM sources")
            assert await one(conn, "SELECT pg_current_xact_id_if_assigned()") is None
            inside_status = conn.info.transaction_status
        assert inside_status == TransactionStatus.INTRANS
        assert conn.info.transaction_status == TransactionStatus.IDLE
        assert attributes(conn) == before
        assert await one(conn, "SHOW transaction_isolation") == default
        if not autocommit:
            await conn.rollback()
        assert conn.info.transaction_status == TransactionStatus.IDLE


@pytest.mark.parametrize("autocommit", KINDS)
async def test_a_write_fails_and_the_connection_is_idle_after(
    db_url: str, autocommit: bool
) -> None:
    async with opened(db_url, autocommit) as conn:
        before = attributes(conn)
        with pytest.raises(errors.ReadOnlySqlTransaction):
            async with snapshot(conn, statement_timeout_ms=BOUND_MS):
                await conn.execute(
                    b"INSERT INTO sources (name, connector_type) VALUES ('synthetic', 'fake')"
                )
        assert conn.info.transaction_status == TransactionStatus.IDLE
        assert attributes(conn) == before
        assert await one(conn, "SELECT count(*) FROM sources") == 0


@pytest.mark.parametrize("autocommit", KINDS)
async def test_the_snapshot_is_rolled_back_never_committed(db_url: str, autocommit: bool) -> None:
    async with opened(db_url, autocommit) as conn:
        # A temporary table of this test's own connection: a read-only transaction may write it,
        # so a commit at the end of the snapshot would keep the row.
        await conn.execute(b"CREATE TEMP TABLE written (x int)")
        if not autocommit:
            await conn.commit()
        async with snapshot(conn, statement_timeout_ms=BOUND_MS):
            await conn.execute(b"INSERT INTO written VALUES (1)")
            assert await one(conn, "SELECT count(*) FROM written") == 1
        assert conn.info.transaction_status == TransactionStatus.IDLE
        assert await one(conn, "SELECT count(*) FROM written") == 0


@pytest.mark.parametrize("autocommit", KINDS)
@pytest.mark.parametrize("end", ["commit", "rollback"])
async def test_ending_the_snapshot_early_raises(db_url: str, autocommit: bool, end: str) -> None:
    async with opened(db_url, autocommit) as conn:
        with pytest.raises(psycopg.ProgrammingError):
            async with snapshot(conn, statement_timeout_ms=BOUND_MS):
                await getattr(conn, end)()
        assert conn.info.transaction_status == TransactionStatus.IDLE


async def test_a_connection_in_a_transaction_is_refused_and_left_alone(db_url: str) -> None:
    async with opened(db_url, False) as conn:
        await conn.execute(b"CREATE TEMP TABLE mine (x int)")
        await conn.execute(b"INSERT INTO mine VALUES (1)")
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        with pytest.raises(SnapshotUnavailable) as raised:
            async with snapshot(conn, statement_timeout_ms=BOUND_MS):
                pytest.fail("a snapshot inside another transaction")
        assert str(raised.value) == "the connection is not idle"
        # Neither rolled back (the row is still there, in the same transaction) ...
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        assert await one(conn, "SELECT count(*) FROM mine") == 1
        assert await one(conn, "SELECT current_setting('transaction_isolation')") == (
            "read committed"
        )
        # ... nor committed: rolling back the caller's transaction removes the table.
        await conn.rollback()
        exists = await one(conn, "SELECT to_regclass('pg_temp.mine') IS NOT NULL")
        assert exists is False


class SettingsLiar:
    """A stand-in connection (a delegating proxy around a real one) whose settings read answers
    ``read committed``: the snapshot must refuse it."""

    def __init__(self, inner: Connection) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if b"current_setting('transaction_isolation')" in query_text(query):
            return await self._inner.execute(b"SELECT 'read committed', 'on', '10s'")
        return await self._inner.execute(query, params)


@pytest.mark.parametrize("autocommit", KINDS)
async def test_a_settings_read_that_is_not_the_snapshot_is_refused(
    db_url: str, autocommit: bool
) -> None:
    async with opened(db_url, autocommit) as conn:
        liar = cast(Connection, SettingsLiar(conn))
        with pytest.raises(SnapshotUnavailable) as raised:
            async with snapshot(liar, statement_timeout_ms=BOUND_MS):
                pytest.fail("a snapshot that is not repeatable read")
        assert str(raised.value) == "the transaction is not a read-only snapshot"
        assert raised.value.__context__ is None
        assert conn.info.transaction_status == TransactionStatus.IDLE
