"""A connection given back during a cancellation is not lost to the pool (M12-64,
``docs/work/M12-64.md``). Real PostgreSQL, the app's kind of pool; synthetic data only.

The pool's lock and its ``putconn`` are reached through the pool object, to hold the moment at
which a connection goes back.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.pq import TransactionStatus

from brain.config import Settings
from brain.core import db
from brain.core.db import Database
from brain.core.run_bound import run_bound
from brain.testing.freezing_proxy import FreezingProxy, freezing_proxy

pytestmark = pytest.mark.anyio

Conn = psycopg.AsyncConnection[Any]

BOUND = 1.0
"""The bound of a run that ``run_bound`` cuts three times."""
ENDING = BOUND + 2 + 1.5
"""The bound, the two seconds that the ending may take, and slack."""
PSYCOPG = 10.0 + 3.0
"""What psycopg takes for its cancel request and the wait after it, and slack."""


class Boom(Exception):
    pass


@asynccontextmanager
async def database(url: str, secrets: Path, **pool: int) -> AsyncIterator[Database]:
    """A ``Database`` on the server of ``url``, its pool filled; of one connection by default."""
    parts = conninfo_to_dict(url)
    (secrets / "database_password").write_text(str(parts["password"]))
    settings = Settings(
        secrets_dir=secrets,
        database_host=str(parts["host"]),
        database_port=int(str(parts["port"])),
        database_name=str(parts["dbname"]),
        database_user=str(parts["user"]),
        database_pool_min=pool.get("minimum", 1),
        database_pool_max=pool.get("maximum", 1),
    )
    opened = Database(settings)
    await opened.open()
    try:
        await opened._pool.wait()
        yield opened
    finally:
        await opened.close()


async def until(true: Callable[[], object], seconds: float = 5.0) -> None:
    async with asyncio.timeout(seconds):
        while not true():
            await asyncio.sleep(0.005)


async def served(used: Database) -> Conn:
    """The next run gets a connection and an answer; a pool that lost its one times out."""
    async with used.connection() as conn:
        cursor = await conn.execute("SELECT 1")
        assert await cursor.fetchone() == (1,)
        return conn


async def sessions(url: str) -> int:
    """The platform's sessions on the database of ``url``."""
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        cursor = await conn.execute(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND application_name = 'brain'"
        )
        row = await cursor.fetchone()
        assert row is not None
        return int(row[0])


async def no_session(url: str) -> None:
    async with asyncio.timeout(5):
        while await sessions(url):
            await asyncio.sleep(0.01)


class Run:
    """A run that holds a connection until :meth:`leave`, then ends its block, with an error when
    ``fails``."""

    def __init__(self, used: Database, fails: bool = False) -> None:
        self.entered = asyncio.Event()
        self._leave = asyncio.Event()
        self.conn: Conn
        self.task = asyncio.create_task(self._run(used, fails))

    async def _run(self, used: Database, fails: bool) -> None:
        async with used.connection() as conn:
            await conn.execute("SELECT 1")
            self.conn = conn
            self.entered.set()
            await self._leave.wait()
            if fails:
                raise Boom

    def leave(self) -> None:
        self._leave.set()


async def waiting_for_the_pool(used: Database, run: Run) -> None:
    """Let the block end; returns when the connection waits for the pool's lock, which the caller
    holds."""
    run.leave()
    await until(lambda: used._pool._lock._waiters)


# --- criterion 1: cancelled while the connection goes back -----------------------------------


@pytest.mark.parametrize("cancels", [1, 3], ids=["once", "three times"])
@pytest.mark.parametrize("fails", [False, True], ids=["success", "error"])
async def test_a_run_cancelled_while_it_gives_back_does_not_lose_the_connection(
    migrated_database_url: str, tmp_path: Path, fails: bool, cancels: int
) -> None:
    async with database(migrated_database_url, tmp_path) as used:
        run = Run(used, fails)
        await run.entered.wait()
        async with used._pool._lock:
            await waiting_for_the_pool(used, run)
            for _ in range(cancels):
                run.task.cancel()
                await asyncio.sleep(0.01)
            assert run.task.cancelled()  # the cancellation ended the wait, the lock still held
        assert await served(used) is run.conn


# --- criterion 2: a frozen path ----------------------------------------------------------------


@asynccontextmanager
async def behind_a_proxy(url: str, secrets: Path) -> AsyncIterator[tuple[FreezingProxy, Database]]:
    async with freezing_proxy(url) as (proxy, proxied), database(proxied, secrets) as used:
        try:
            yield proxy, used
        finally:
            proxy.thaw()


def new_connections_get_through(used: Database, url: str) -> None:
    """From now on the pool connects past the proxy; what is behind the proxy stays frozen."""
    assert isinstance(used._pool.kwargs, dict)
    used._pool.kwargs["port"] = int(str(conninfo_to_dict(url)["port"]))


async def nothing_left(proxy: FreezingProxy, before: set[asyncio.Task[Any]]) -> None:
    """A second later no task is left but the proxy's own."""
    await asyncio.sleep(1)
    assert not asyncio.all_tasks() - before - proxy._pumps


async def _statement(conn: Conn) -> None:
    await conn.execute("SELECT 'frozen here'")


async def _rollback(conn: Conn) -> None:
    await conn.execute("SELECT 1")
    raise Boom


@pytest.mark.parametrize("thrice", [True, False], ids=["cut three times", "cut once"])
@pytest.mark.parametrize(
    ("block", "freeze_at"),
    [(_statement, b"frozen here"), (_rollback, b"ROLLBACK")],
    ids=["in a statement", "in the rollback"],
)
async def test_a_run_cut_on_a_frozen_path_ends_and_the_pool_of_one_serves(
    migrated_database_url: str,
    tmp_path: Path,
    block: Callable[[Conn], Any],
    freeze_at: bytes,
    thrice: bool,
) -> None:
    async with behind_a_proxy(migrated_database_url, tmp_path) as (proxy, used):
        before = asyncio.all_tasks()

        async def run() -> None:
            async with run_bound(BOUND if thrice else None), used.connection() as conn:
                await block(conn)

        frozen = proxy.freeze_at(freeze_at)
        task = asyncio.create_task(run())
        async with asyncio.timeout(5):
            await frozen.wait()
        new_connections_get_through(used, migrated_database_url)
        if not thrice:
            task.cancel()
        done, _ = await asyncio.wait({task}, timeout=ENDING if thrice else PSYCOPG)
        assert done
        with pytest.raises(TimeoutError if thrice else asyncio.CancelledError):
            task.result()
        await nothing_left(proxy, before)
        await served(used)


@pytest.mark.parametrize("thrice", [True, False], ids=["cut three times", "cut once"])
async def test_a_connection_still_in_a_transaction_is_closed_not_rolled_back(
    migrated_database_url: str, tmp_path: Path, thrice: bool
) -> None:
    """The rollback is cut before it sends: the test holds the connection's lock, which it waits
    for. ``putconn`` would send it again, on the frozen path."""
    async with behind_a_proxy(migrated_database_url, tmp_path) as (proxy, used):
        before = asyncio.all_tasks()
        held: list[Conn] = []
        leaving = asyncio.Event()

        async def run() -> None:
            async with run_bound(BOUND if thrice else None), used.connection() as conn:
                await conn.execute("SELECT 1")
                proxy.freeze()
                await conn.lock.acquire()
                held.append(conn)
                leaving.set()
                raise Boom

        task = asyncio.create_task(run())
        async with asyncio.timeout(5):
            await leaving.wait()
        conn = held[0]
        assert conn.lock._waiters  # the rollback waits for the lock and has sent nothing
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        new_connections_get_through(used, migrated_database_url)
        if not thrice:
            task.cancel()
        await until(lambda: not conn.lock._waiters)  # the cancellation has ended the rollback
        conn.lock.release()
        done, _ = await asyncio.wait({task}, timeout=ENDING)
        assert done
        with pytest.raises(TimeoutError if thrice else asyncio.CancelledError):
            task.result()
        await nothing_left(proxy, before)
        assert conn.closed
        assert await served(used) is not conn


# --- criterion 3, and decision 3: closed meanwhile ----------------------------------------------


@pytest.mark.parametrize("cancelled", [True, False], ids=["run cancelled", "run waiting"])
async def test_close_while_a_connection_waits_for_the_pool(
    migrated_database_url: str, tmp_path: Path, caplog: pytest.LogCaptureFixture, cancelled: bool
) -> None:
    before = asyncio.all_tasks()
    async with database(migrated_database_url, tmp_path) as used:
        run = Run(used)
        await run.entered.wait()
        async with used._pool._lock:
            await waiting_for_the_pool(used, run)
            if cancelled:
                run.task.cancel()
                await asyncio.wait({run.task})
            closing = asyncio.create_task(used.close())
            await asyncio.sleep(0.05)
            assert not closing.done()
        async with asyncio.timeout(5):
            await closing
        if not cancelled:
            await run.task
        assert run.conn.closed
    assert not asyncio.all_tasks() - before
    await no_session(migrated_database_url)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def hold_putconn(used: Database) -> tuple[asyncio.Event, asyncio.Event]:
    """``putconn`` does not start before the second event is set; the first says it was asked."""
    asked, go = asyncio.Event(), asyncio.Event()
    real = used._pool.putconn

    async def held(conn: Conn) -> None:
        asked.set()
        await go.wait()
        await real(conn)

    used._pool.putconn = held  # type: ignore[method-assign]
    return asked, go


async def test_close_waits_for_a_connection_on_its_way_back(
    migrated_database_url: str, tmp_path: Path
) -> None:
    async with database(migrated_database_url, tmp_path) as used:
        asked, go = hold_putconn(used)
        run = Run(used)
        await run.entered.wait()
        run.leave()
        await asked.wait()
        run.task.cancel()
        await asyncio.wait({run.task})
        closing = asyncio.create_task(used.close())
        await asyncio.wait({closing}, timeout=0.2)
        assert not closing.done()
        go.set()
        async with asyncio.timeout(5):
            await closing
        assert run.conn.closed
    await no_session(migrated_database_url)


async def test_close_does_not_wait_for_ever(
    migrated_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db, "RETURN_TIMEOUT_SECONDS", 0.2)
    before = asyncio.all_tasks()
    async with database(migrated_database_url, tmp_path) as used:
        asked, go = hold_putconn(used)
        run = Run(used)
        await run.entered.wait()
        run.leave()
        await asked.wait()
        closing = asyncio.create_task(used.close())
        done, _ = await asyncio.wait({closing}, timeout=5)
        if not done:  # let the test end
            go.set()
        assert done
        await asyncio.wait({run.task}, timeout=5)
        assert run.task.cancelled()  # the run that waited for the giving back
        assert run.conn.closed
    assert not asyncio.all_tasks() - before
    await no_session(migrated_database_url)


# --- criterion 4: as before ---------------------------------------------------------------------


@pytest.mark.parametrize("fails", [False, True], ids=["success", "error"])
async def test_after_the_block_the_connection_is_in_the_pool(
    migrated_database_url: str, tmp_path: Path, fails: bool
) -> None:
    async with database(migrated_database_url, tmp_path, maximum=2) as used:
        first: list[Conn] = []
        error = Boom()

        async def run() -> None:
            async with used.connection() as conn:
                first.append(conn)
                await conn.execute("CREATE TABLE IF NOT EXISTS m12_64 (n int)")
                await conn.execute("TRUNCATE m12_64")
                await conn.commit()
                await conn.execute("INSERT INTO m12_64 VALUES (1)")
                if fails:
                    raise error

        if fails:
            with pytest.raises(Boom) as raised:
                await run()
            assert raised.value is error
        else:
            await run()
        stats = used._pool.get_stats()
        assert (stats["pool_size"], stats["pool_available"]) == (1, 1)
        async with used.connection() as conn:
            assert conn is first[0]
            cursor = await conn.execute("SELECT count(*) FROM m12_64")
            assert await cursor.fetchone() == (0 if fails else 1,)
            await conn.execute("DROP TABLE m12_64")
        assert used._pool.get_stats()["connections_num"] == 1


async def _asleep(conn: Conn) -> None:
    await conn.execute("SELECT pg_sleep(30)")


async def _commit(conn: Conn) -> None:
    await conn.execute("SELECT 1")


@pytest.mark.parametrize(
    ("block", "cut_at"),
    [(_asleep, b"pg_sleep"), (_commit, b"COMMIT"), (_rollback, b"ROLLBACK")],
    ids=["a statement", "the commit", "the rollback"],
)
async def test_a_run_cancelled_leaves_a_pool_that_serves_the_next(
    migrated_database_url: str, tmp_path: Path, block: Callable[[Conn], Any], cut_at: bytes
) -> None:
    async with behind_a_proxy(migrated_database_url, tmp_path) as (proxy, used):

        async def run() -> None:
            async with used.connection() as conn:
                await block(conn)

        # A statement reaches the server; an ending is held until after the cancellation.
        sent = proxy.watch(cut_at) if block is _asleep else proxy.freeze_at(cut_at)
        task = asyncio.create_task(run())
        async with asyncio.timeout(5):
            await sent.wait()
        task.cancel()
        await asyncio.sleep(0.05)
        proxy.thaw()
        done, _ = await asyncio.wait({task}, timeout=PSYCOPG)
        assert done
        assert task.cancelled()
        await served(used)
