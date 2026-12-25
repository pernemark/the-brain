"""What nothing noticed in the way back to the pool (M12-57, amendment 1 of ``docs/work/M12-57.md``,
criterion 8). Real PostgreSQL, synthetic data only; the pool is reached as in
``test_db_give_back.py``. Each docstring names the change that turns the test red.
"""

from __future__ import annotations

import asyncio
import gc
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.core import db
from tests.core.test_db_give_back import (
    ENDING,
    Conn,
    Run,
    behind_a_proxy,
    database,
    hold_putconn,
    new_connections_get_through,
    nothing_left,
    served,
    until,
)

pytestmark = pytest.mark.anyio


async def test_a_connection_in_error_whose_rollback_was_cut_is_closed(
    migrated_database_url: str, tmp_path: Path
) -> None:
    """``putconn`` would send the rollback again, on the frozen path.
    Mutation: ``== INTRANS`` for ``!= IDLE``."""
    async with behind_a_proxy(migrated_database_url, tmp_path) as (proxy, used):
        before = asyncio.all_tasks()
        held: list[Conn] = []
        leaving = asyncio.Event()

        async def run() -> None:
            async with used.connection() as conn:
                try:
                    await conn.execute("SELECT 1 / 0")
                except psycopg.errors.DivisionByZero:
                    proxy.freeze()
                    await conn.lock.acquire()  # the rollback waits for it and sends nothing
                    held.append(conn)
                    leaving.set()
                    raise

        task = asyncio.create_task(run())
        async with asyncio.timeout(5):
            await leaving.wait()
        conn = held[0]
        await until(lambda: conn.lock._waiters)
        assert conn.info.transaction_status == TransactionStatus.INERROR
        new_connections_get_through(used, migrated_database_url)
        task.cancel()
        await until(lambda: not conn.lock._waiters)
        conn.lock.release()
        done, _ = await asyncio.wait({task}, timeout=ENDING)
        assert done
        assert task.cancelled()
        await nothing_left(proxy, before)
        assert conn.closed
        assert await served(used) is not conn


@pytest.mark.parametrize("cancelled", [False, True], ids=["waited for", "run cancelled"])
async def test_nothing_is_kept_of_a_connection_that_is_back(
    migrated_database_url: str, tmp_path: Path, cancelled: bool
) -> None:
    """Mutation: ``_give_back`` without its done callback."""
    async with database(migrated_database_url, tmp_path) as used:
        asked, go = hold_putconn(used)
        run = Run(used)
        await run.entered.wait()
        run.leave()
        await asked.wait()
        (task,) = used._returning
        if cancelled:
            run.task.cancel()
        go.set()
        await asyncio.wait({run.task, task})
        await until(lambda: not used._returning)
        assert run.task.cancelled() == cancelled


class Gates:
    """Holds each connection on its way back until it is let go, and records what happens."""

    def __init__(self, used: db.Database) -> None:
        self.events: list[object] = []
        self.gates: dict[Conn, asyncio.Event] = {}
        real_put, real_close = used._pool.putconn, used._pool.close

        async def putconn(conn: Conn) -> None:
            gate = self.gates[conn] = asyncio.Event()
            await gate.wait()
            await real_put(conn)
            self.events.append(conn)

        async def close(*args: Any) -> None:
            self.events.append("closed")
            await real_close(*args)

        used._pool.putconn = putconn  # type: ignore[method-assign]
        used._pool.close = close  # type: ignore[method-assign, assignment]


async def test_close_waits_for_one_that_begins_while_it_waits(
    migrated_database_url: str, tmp_path: Path
) -> None:
    """Mutation: ``if`` for ``while`` in ``close``."""
    async with database(migrated_database_url, tmp_path, minimum=2, maximum=2) as used:
        gates = Gates(used)
        first, second = Run(used), Run(used)
        await first.entered.wait()
        await second.entered.wait()
        first.leave()
        await until(lambda: first.conn in gates.gates)
        closing = asyncio.create_task(used.close())
        await asyncio.sleep(0.05)  # it waits for the first
        second.leave()
        await until(lambda: second.conn in gates.gates)
        gates.gates[first.conn].set()
        await until(lambda: gates.events)
        await asyncio.sleep(0.05)
        assert gates.events == [first.conn]
        gates.gates[second.conn].set()
        async with asyncio.timeout(5):
            await closing
        assert gates.events == [first.conn, second.conn, "closed"]
        await asyncio.gather(first.task, second.task)


async def test_close_waits_for_the_late_ones_that_it_cancelled(
    migrated_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: ``close`` without the ``gather``."""
    monkeypatch.setattr(db, "RETURN_TIMEOUT_SECONDS", 0.1)
    async with database(migrated_database_url, tmp_path) as used:
        gates = Gates(used)
        run = Run(used)
        await run.entered.wait()
        run.leave()
        await until(lambda: run.conn in gates.gates)
        (late,) = used._returning
        ended: list[bool] = []
        close = used._pool.close

        async def closes(*args: Any) -> None:
            ended.append(late.done())
            await close(*args)

        used._pool.close = closes  # type: ignore[method-assign, assignment]
        async with asyncio.timeout(5):
            await used.close()
        assert ended == [True]
        assert late.cancelled()
        assert run.conn.closed
        await asyncio.wait({run.task}, timeout=5)


async def test_a_giving_back_that_raises_after_its_caller_has_left_is_not_logged(
    migrated_database_url: str, tmp_path: Path
) -> None:
    """asyncio would log the exception with its text when the task goes.
    Mutation: the callback does not look at the exception."""
    said: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    handler = loop.get_exception_handler()
    async with database(migrated_database_url, tmp_path) as used:
        asked, go = asyncio.Event(), asyncio.Event()
        real = used._pool.putconn

        async def refused(conn: Conn) -> None:
            asked.set()
            await go.wait()
            await real(conn)
            raise RuntimeError("synthetic")

        used._pool.putconn = refused  # type: ignore[method-assign]
        run = Run(used)
        await run.entered.wait()
        run.leave()
        await asked.wait()
        loop.set_exception_handler(lambda _, context: said.append(context))
        try:
            (task,) = used._returning
            run.task.cancel()
            await asyncio.wait({run.task})
            assert run.task.cancelled()
            go.set()
            await asyncio.wait({task})
            await asyncio.sleep(0)  # its callbacks
            del task, run  # the cancelled caller's traceback names the task
            gc.collect()
            assert said == []
        finally:
            loop.set_exception_handler(handler)
            used._pool.putconn = real  # type: ignore[method-assign]


async def test_a_giving_back_that_raises_is_the_error_of_its_caller(
    migrated_database_url: str, tmp_path: Path
) -> None:
    async with database(migrated_database_url, tmp_path) as used:
        real = used._pool.putconn

        async def refused(conn: Conn) -> None:
            await real(conn)
            raise RuntimeError("synthetic")

        used._pool.putconn = refused  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="synthetic"):
            await served(used)
        used._pool.putconn = real  # type: ignore[method-assign]


async def test_a_giving_back_that_is_cancelled_leaves_nothing_in_the_log(
    migrated_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``close`` cancels one that is late. Asked for its exception, a cancelled task raises, and
    asyncio logs that as an error of the callback (M12-91).
    Mutation: ``_returned`` without its look at ``task.cancelled()``."""
    said: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    handler = loop.get_exception_handler()
    monkeypatch.setattr(db, "RETURN_TIMEOUT_SECONDS", 0.05)
    async with database(migrated_database_url, tmp_path) as used:
        gates = Gates(used)
        run = Run(used)
        await run.entered.wait()
        run.leave()
        await until(lambda: run.conn in gates.gates)
        (late,) = used._returning
        loop.set_exception_handler(lambda _, context: said.append(context))
        try:
            await used.close()
            assert late.cancelled()
            await asyncio.wait({run.task})
            assert used._returning == set()  # its callback has run
            assert said == []
        finally:
            loop.set_exception_handler(handler)
