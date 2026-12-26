"""A cancelled job leaves no lock of the index on a pooled connection (M12-89,
``docs/work/M12-89.md``). Real PostgreSQL, a pool of one, so that the next block gets the same
connection; synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.db import Database
from brain.search import index_locks
from brain.search.search_errors import IndexBusy, RebuildBusy
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.search.locks_support import (
    HANG,
    HELD,
    Conn,
    Observer,
    Steps,
    database,
    own_locks,
)

pytestmark = pytest.mark.anyio

SOURCE = UUID("00000000-0000-4000-8000-000000000089")
WORK_STEPS = 2


@dataclass(frozen=True)
class Lock:
    name: str
    take: Callable[[Conn], AbstractAsyncContextManager[Any]]
    key: int
    shared: bool = False
    refusal: type[Exception] | None = IndexBusy  # ``None``: it yields ``False``

    @property
    def statements(self) -> list[str]:
        """What taking and giving back send."""
        if self.shared:
            return ["pg_try_advisory_lock_shared", "pg_advisory_unlock_shared"]
        if self.refusal is RebuildBusy:
            return ["pg_try_advisory_lock", "pg_advisory_unlock"]
        return ["set_config", "pg_advisory_lock", "pg_advisory_unlock"]


LOCKS = (
    Lock(
        "shared_index_lock",
        index_locks.shared_index_lock,
        index_locks.INDEX_LOCK,
        shared=True,
        refusal=None,
    ),
    Lock("rebuild_lock", index_locks.rebuild_lock, index_locks.REBUILD_LOCK, refusal=RebuildBusy),
    Lock(
        "source_lock",
        lambda conn: index_locks.source_lock(conn, SOURCE),
        index_locks.lock_key(SOURCE),
    ),
    Lock(
        "code_lock",
        lambda conn: index_locks.code_lock(conn, SOURCE),
        index_locks._key(index_locks._CODE_DOMAIN + SOURCE.bytes),
    ),
    Lock("create_lock", index_locks.create_lock, index_locks.CREATE_LOCK),
    Lock(
        "index_lock",
        lambda conn: index_locks.index_lock(conn, index_locks.LOCK_TIMEOUT_SECONDS),
        index_locks.INDEX_LOCK,
    ),
)
EACH = pytest.mark.parametrize("lock", LOCKS, ids=lambda lock: lock.name)
WAITING = pytest.mark.parametrize("lock", LOCKS[2:], ids=lambda lock: lock.name)


@dataclass
class World:
    database: Database
    other: Observer


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    with temporary_database(services.database_url(), migrate=False) as url:
        async with database(url, tmp_path) as used:
            other = Observer(url)
            try:
                yield World(used, other)
            finally:
                other.close()


@dataclass
class Cut:
    met: str | None  # what the first cancellation met; ``None``: the run went through
    left: bool  # whether a lock stayed


async def cut(world: World, lock: Lock, cuts: frozenset[int]) -> Cut:
    """Take ``lock``, work and give it back, cancelled at the steps ``cuts``; then look."""
    phase = "taking"
    met: list[str] = []
    seen: list[tuple[Conn, int]] = []

    async def under(conn: Conn) -> None:
        nonlocal phase
        async with lock.take(conn):
            phase = "work"
            for _ in range(WORK_STEPS):
                await asyncio.sleep(0)
            phase = "unlock"

    async def run() -> None:
        async with world.database.connection() as conn:
            seen.append((conn, conn.info.backend_pid))
            await Steps(under(conn), cuts, lambda: met.append(phase))

    task = asyncio.create_task(run())
    await asyncio.wait({task})
    assert task.cancelled() == bool(met), "the cancellation is passed on"
    if not met:
        task.result()
    conn, pid = seen[0]
    if conn.closed:
        await world.other.gone(pid)
    async with asyncio.timeout(HANG), world.database.connection() as after:
        left = await own_locks(after) > 0 or not world.other.free(lock.key)
        if left:
            await after.execute("SELECT pg_advisory_unlock_all()")  # for the next step
    assert world.database._pool.get_stats()["pool_size"] == 1
    return Cut(met[0] if met else None, left)


async def every_step(
    world: World, lock: Lock, again: int | None = None
) -> tuple[list[int], Counter[str]]:
    """Cancel at the first, second, ... step until the run goes through once; the steps at which
    a lock stayed, and what the cancellations met."""
    left: list[int] = []
    met: Counter[str] = Counter()
    step = 0
    while True:
        step += 1
        cuts = {step} if again is None else {step, step + again}
        found = await cut(world, lock, frozenset(cuts))
        if found.left:
            left.append(step)
        if found.met is None:  # it ran through: it has fewer steps
            return left, met
        met[found.met] += 1


@EACH
async def test_a_cancellation_at_any_step_leaves_no_lock(world: World, lock: Lock) -> None:
    left, met = await every_step(world, lock)
    assert not left, f"a lock stayed after a cancellation at step {left} of {met.total()}"
    assert set(met) == {"taking", "work", "unlock"}, met
    assert met["work"] == WORK_STEPS


@pytest.mark.parametrize("again", [1, 2, 3])
@pytest.mark.parametrize("lock", [LOCKS[0], LOCKS[1], LOCKS[4]], ids=lambda lock: lock.name)
async def test_a_second_cancellation_leaves_no_lock(world: World, lock: Lock, again: int) -> None:
    left, met = await every_step(world, lock, again)
    assert not left, f"a lock stayed after cancellations at step {left} and {again} later"
    assert set(met) == {"taking", "work", "unlock"}, met


@pytest.mark.parametrize("twice", [False, True], ids=["once", "twice"])
@EACH
async def test_the_work_has_ended_before_the_lock_is_free(
    world: World, lock: Lock, twice: bool
) -> None:
    """Each step of the work that goes on is a statement on the connection of the lock, as a
    holder's work is: an unlock beside it would be carried out between two of them."""
    working = asyncio.Event()
    refused: list[bool] = []
    absorbed = 0

    async def statement(conn: Conn) -> None:
        async with conn.transaction():
            await conn.execute("SELECT 1")

    async def run() -> None:
        nonlocal absorbed
        async with world.database.connection() as conn, lock.take(conn):
            try:
                working.set()
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                for step in range(5):
                    refused.append(not world.other.free(lock.key))
                    if twice and step == 1:
                        task.cancel()
                    try:
                        await statement(conn)
                    except asyncio.CancelledError:
                        absorbed += 1  # work that goes on all the same
                refused.append(not world.other.free(lock.key))
                raise

    task = asyncio.create_task(run())
    async with asyncio.timeout(HANG):
        await working.wait()
    task.cancel()
    await asyncio.wait({task})
    assert task.cancelled()
    assert refused == [True] * 6
    assert absorbed == int(twice)
    assert world.other.free(lock.key)


def record(conn: Conn, monkeypatch: pytest.MonkeyPatch, broken: str | None = None) -> list[str]:
    """The statements that ``conn`` is given; one that holds ``broken`` fails on the server."""
    sent: list[str] = []
    real = conn.execute

    async def execute(query: str | bytes, params: Any = None) -> Any:
        text = query.decode() if isinstance(query, bytes) else query
        sent.append(text)
        if broken is not None and broken in text:
            await real("SELECT 1 / 0")
        return await real(query, params)

    monkeypatch.setattr(conn, "execute", execute)
    return sent


def names(sent: list[str]) -> list[str]:
    return [statement.removeprefix("SELECT ").split("(")[0] for statement in sent]


async def next_block(world: World) -> Conn:
    async with asyncio.timeout(HANG), world.database.connection() as conn:
        assert await own_locks(conn) == 0
        return conn


@EACH
async def test_ordinary_work_is_as_it_was(
    world: World, lock: Lock, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world.database.connection() as conn:
        sent = record(conn, monkeypatch)
        async with lock.take(conn):
            assert not world.other.free(lock.key)
    assert names(sent) == lock.statements
    assert world.other.free(lock.key)
    assert await next_block(world) is conn
    assert not conn.closed


@EACH
async def test_a_refused_lock_is_not_given_back(
    world: World, lock: Lock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_locks, "LOCK_TIMEOUT_SECONDS", 0.2)
    world.other.one("SELECT pg_advisory_lock(%s)", lock.key)
    async with world.database.connection() as conn:
        sent = record(conn, monkeypatch)
        if lock.refusal is None:
            async with lock.take(conn) as granted:
                assert granted is False
        else:
            with pytest.raises(lock.refusal):
                async with lock.take(conn):
                    pytest.fail("granted")
    assert names(sent) == lock.statements[:-1]
    assert await next_block(world) is conn
    assert not conn.closed
    assert world.other.one("SELECT pg_advisory_unlock(%s)", lock.key) is True


async def while_waiting(world: World, lock: Lock, function: str) -> tuple[Conn, BaseException]:
    """Take ``lock``, which another session holds, and call ``function`` on the session that
    waits for it; the connection and the error that the caller got."""
    world.other.one("SELECT pg_advisory_lock(%s)", lock.key)
    seen: list[Conn] = []

    async def run() -> None:
        async with world.database.connection() as conn:
            seen.append(conn)
            async with lock.take(conn):
                pytest.fail("granted")

    task = asyncio.create_task(run())
    await world.other.until(lambda: world.other.one(f"{HELD} AND NOT l.granted"))
    conn = seen[0]
    pid = conn.info.backend_pid
    assert world.other.one(f"SELECT {function}(%s)", pid) is True
    await asyncio.wait({task})
    error = task.exception()
    assert error is not None
    if conn.closed:
        await world.other.gone(pid)
    assert world.other.one("SELECT pg_advisory_unlock(%s)", lock.key) is True
    assert world.other.free(lock.key)
    return conn, error


@WAITING
async def test_an_error_while_the_lock_is_taken_keeps_the_connection(
    world: World, lock: Lock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_locks, "LOCK_TIMEOUT_SECONDS", HANG)
    conn, error = await while_waiting(world, lock, "pg_cancel_backend")
    assert type(error) is psycopg.errors.QueryCanceled
    assert await next_block(world) is conn
    assert not conn.closed


@WAITING
async def test_an_error_after_the_lock_is_granted_gives_it_back(
    world: World, lock: Lock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The statement that takes the lock is carried out, and its transaction then fails: the unlock
    is sent all the same (M12-89 decision 1). Mutation: no unlock after an error of the taking."""
    async with world.database.connection() as conn:
        sent: list[str] = []
        real = conn.execute

        async def execute(query: str | bytes, params: Any = None) -> Any:
            text = query.decode() if isinstance(query, bytes) else query
            sent.append(text)
            found = await real(query, params)
            if "pg_advisory_lock" in text:
                await real("SELECT 1 / 0")
            return found

        monkeypatch.setattr(conn, "execute", execute)
        with pytest.raises(psycopg.errors.DivisionByZero):
            async with lock.take(conn):
                pytest.fail("granted")
    assert names(sent) == lock.statements
    assert world.other.free(lock.key)
    assert await next_block(world) is conn
    assert not conn.closed


@WAITING
async def test_a_session_that_ends_while_the_lock_is_taken(
    world: World, lock: Lock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_locks, "LOCK_TIMEOUT_SECONDS", HANG)
    conn, error = await while_waiting(world, lock, "pg_terminate_backend")
    assert type(error) is psycopg.errors.AdminShutdown
    assert await next_block(world) is not conn


@EACH
async def test_an_error_of_the_unlock_closes_the_connection(
    world: World, lock: Lock, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world.database.connection() as conn:
        pid = conn.info.backend_pid
        sent = record(conn, monkeypatch, broken="unlock")
        async with lock.take(conn):
            pass
    assert names(sent) == lock.statements
    assert conn.closed
    await world.other.gone(pid)
    assert world.other.free(lock.key)
    assert await next_block(world) is not conn
