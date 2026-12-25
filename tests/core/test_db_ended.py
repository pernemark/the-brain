"""A pooled connection that has ended is thrown away before it is used (M12-86,
``docs/work/M12-86.md``). Real PostgreSQL, the app's kind of pool; synthetic data only. The numbers
in the docstrings are the acceptance criteria.

A test never waits for a time to learn that a connection has ended: it looks at the sockets.
"""

from __future__ import annotations

import asyncio
import select
import socket
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Generator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import PoolTimeout
from psycopg_pool.base import AttemptWithBackoff

from brain.config import Settings
from brain.core import db
from brain.core.db import Database
from brain.testing.freezing_proxy import FreezingProxy
from brain.testing.postgres import with_port

pytestmark = pytest.mark.anyio

Conn = psycopg.AsyncConnection[Any]

HANG = 60.0
"""A guard against a test that would wait for ever; nothing is decided by it."""
PATIENT = 30.0
"""The pool's time-out where the test expects its connections: no result depends on it."""
END = select.POLLRDHUP  # the other side has closed
MESSAGE = select.POLLIN  # something waits to be read
KEY = 8_612_086


@asynccontextmanager
async def database(
    url: str, secrets: Path, size: int, timeout: float = PATIENT
) -> AsyncIterator[Database]:
    """A ``Database`` on the server of ``url``, its pool of ``size`` filled."""
    parts = conninfo_to_dict(url)
    (secrets / "database_password").write_text(str(parts["password"]))
    settings = Settings(
        secrets_dir=secrets,
        database_host=str(parts["host"]),
        database_port=int(str(parts["port"])),
        database_name=str(parts["dbname"]),
        database_user=str(parts["user"]),
        database_pool_min=size,
        database_pool_max=size,
        database_connect_timeout=timeout,
    )
    opened = Database(settings)
    await opened.open()
    try:
        await opened._pool.wait()
        yield opened
    finally:
        await opened.close()


def shows(conn: Conn, events: int) -> bool:
    waiting = select.poll()
    waiting.register(conn.fileno(), events)
    return any(found & events for _, found in waiting.poll(0))


async def until(true: Callable[[], object]) -> None:
    async with asyncio.timeout(HANG):
        while not true():
            await asyncio.sleep(0.005)


async def seen(conns: Iterable[Conn], events: int = END) -> None:
    """Wait until the socket of each of ``conns`` shows ``events``."""
    held = list(conns)
    await until(lambda: all(shows(conn, events) for conn in held))


def observe(url: str, query: str, *params: object) -> Any:
    """One value, from a session of its own that is not one of the platform's."""
    with psycopg.connect(url, autocommit=True) as conn:
        row = conn.execute(query.encode(), params or None).fetchone()
    assert row is not None
    return row[0]


def end_sessions(url: str) -> int:
    """End every session of the platform on this database; how many there were. That can be more
    than the pool has: the tests share the database, and a session that its client closed a moment
    ago can still be there. So a caller asks for at least its own, and waits for their sockets."""
    return int(
        observe(
            url,
            "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity"
            " WHERE datname = current_database() AND application_name = 'brain'",
        )
    )


async def block(used: Database) -> int:
    """One block that asks the database something; the session that answered."""
    async with asyncio.timeout(HANG), used.connection() as conn:
        cursor = await conn.execute("SELECT pg_backend_pid()")
        row = await cursor.fetchone()
        assert row is not None
        return int(row[0])


async def all_at_once(used: Database, size: int) -> list[Conn]:
    """``size`` blocks that hold their connections at the same time; a pool that has lost one
    cannot."""
    together = asyncio.Barrier(size)
    conns: list[Conn] = []

    async def one() -> None:
        async with used.connection() as conn:
            await conn.execute("SELECT 1")
            conns.append(conn)
            await together.wait()

    async with asyncio.timeout(HANG), asyncio.TaskGroup() as tasks:
        for _ in range(size):
            tasks.create_task(one())
    return conns


async def whole(used: Database, size: int) -> None:
    """The pool counts ``size`` connections, has them all, and gives them out at once."""
    await until(lambda: used._pool.get_stats()["pool_available"] == size)
    assert used._pool.get_stats()["pool_size"] == size
    await all_at_once(used, size)


async def ended_pool(used: Database, url: str, size: int) -> list[Conn]:
    """All ``size`` connections of the pool used, then ended, and the sockets show it."""
    conns = await all_at_once(used, size)
    assert end_sessions(url) >= size
    await seen(conns)
    return conns


def refuse_new_connections(used: Database) -> socket.socket:
    """From now on the pool connects to a port where nothing listens, as to a server that is down.
    The socket holds the port; close it at the end."""
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    assert isinstance(used._pool.kwargs, dict)
    used._pool.kwargs["port"] = holder.getsockname()[1]
    return holder


# --- criterion 1: every connection of the pool has ended ------------------------------------


@pytest.mark.parametrize("size", [1, 10])
async def test_blocks_after_every_session_ended_succeed(
    migrated_database_url: str, tmp_path: Path, size: int
) -> None:
    async with database(migrated_database_url, tmp_path, size) as used:
        old = await ended_pool(used, migrated_database_url, size)
        ended = {conn.info.backend_pid for conn in old}
        for _ in range(20):
            assert await block(used) not in ended
        await whole(used, size)

        await ended_pool(used, migrated_database_url, size)
        await asyncio.gather(*(block(used) for _ in range(30)))
        await whole(used, size)


# --- criterion 3: what still fails, and how -------------------------------------------------


@pytest.mark.parametrize("ended", [False, True], ids=["empty", "ten ended"])
async def test_a_server_that_is_down_is_a_pool_timeout(
    migrated_database_url: str, tmp_path: Path, ended: bool
) -> None:
    async with database(migrated_database_url, tmp_path, 10, timeout=1.0) as used:
        conns = await all_at_once(used, 10)
        with refuse_new_connections(used):
            assert end_sessions(migrated_database_url) >= 10
            await seen(conns)
            if not ended:  # they are met and thrown away by a first block
                with pytest.raises(PoolTimeout):
                    await block(used)
            started = time.monotonic()
            with pytest.raises(PoolTimeout) as raised:
                await block(used)
            assert time.monotonic() - started < 6.0
            assert str(raised.value) == "couldn't get a connection after 1.00 sec"
            assert all(conn.closed for conn in conns)


async def test_all_tries_have_one_time_out_together(
    migrated_database_url: str, tmp_path: Path
) -> None:
    """A pool of one, in use for 3 s; meanwhile the server ends and stays down, and the connection
    comes back. The block that waited gets its error one time-out after its own beginning."""
    bound, held = 5.0, 3.0
    async with database(migrated_database_url, tmp_path, 1, timeout=bound) as used:
        real = used._pool.getconn
        asked: list[tuple[float, float]] = []  # when, and with what time-out

        async def getconn(timeout: float | None = None) -> Conn:
            assert timeout is not None
            asked.append((time.monotonic(), timeout))
            return await real(timeout)

        held_by: list[Conn] = []
        inside, leave = asyncio.Event(), asyncio.Event()

        async def holder() -> None:
            async with used.connection() as conn:
                await conn.execute("SELECT 1")
                await conn.commit()  # idle: the pool hands it on as it is
                held_by.append(conn)
                inside.set()
                await leave.wait()

        holding = asyncio.create_task(holder())
        await inside.wait()
        used._pool.getconn = getconn  # type: ignore[method-assign]
        with refuse_new_connections(used):
            started = time.monotonic()
            waiter = asyncio.create_task(block(used))
            await until(lambda: asked)
            assert end_sessions(migrated_database_url) >= 1
            await seen(held_by)
            await asyncio.sleep(held)  # the time that the time-out goes on in
            leave.set()
            await holding
            with pytest.raises(PoolTimeout):
                await waiter
            elapsed = time.monotonic() - started
    assert len(asked) == 2  # it got the connection, threw it away and asked again
    (begun, given), (again, rest) = asked
    assert again + rest < begun + given + 1.0  # the same end, not another whole time-out
    assert bound - 0.1 < elapsed < bound + held - 0.5


async def test_a_session_ended_inside_a_block_is_its_error_and_the_next_block_succeeds(
    migrated_database_url: str, tmp_path: Path
) -> None:
    async with database(migrated_database_url, tmp_path, 1) as used:

        async def run() -> None:
            async with used.connection() as conn:
                await conn.execute("SELECT 1")
                assert end_sessions(migrated_database_url) >= 1
                await seen([conn])
                await conn.execute("SELECT 1")

        with pytest.raises(psycopg.OperationalError):
            await run()
        await block(used)
        await whole(used, 1)


async def test_the_holder_of_a_session_lock_is_not_moved(
    migrated_database_url: str, tmp_path: Path
) -> None:
    locks = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = %s"
    async with database(migrated_database_url, tmp_path, 2) as used:

        async def holder() -> None:
            async with used.connection() as conn:
                await conn.execute("SELECT pg_advisory_lock(%s)", (KEY,))
                await conn.commit()
                pid = conn.info.backend_pid
                observe(migrated_database_url, "SELECT pg_terminate_backend(%s)", pid)
                await seen([conn])
                assert await block(used) != pid  # another block works at once
                try:
                    await conn.execute("SELECT pg_advisory_lock(%s)", (KEY,))
                finally:
                    assert conn.closed
                    assert observe(migrated_database_url, locks, KEY) == 0  # no second session

        with pytest.raises(psycopg.errors.AdminShutdown):
            await holder()
        await block(used)


# --- criterion 5: what is kept, and what is thrown away -------------------------------------


async def test_a_connection_on_which_nothing_waits_is_kept(
    migrated_database_url: str, tmp_path: Path
) -> None:
    async with database(migrated_database_url, tmp_path, 3) as used:
        pids = {conn.info.backend_pid for conn in await all_at_once(used, 3)}
        assert len(pids) == 3
        for _ in range(100):
            assert await block(used) in pids
        assert used._pool.get_stats()["connections_num"] == 3


class NoEnd(FreezingProxy):
    """Passes on what the server says and never that it has closed."""

    async def _pump(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, from_client: bool
    ) -> None:
        if from_client:
            await super()._pump(reader, writer, from_client)
            return
        while data := await reader.read(65536):
            await self._open.wait()
            writer.write(data)
            await writer.drain()


@asynccontextmanager
async def behind(
    proxy_type: type[FreezingProxy], url: str, secrets: Path, timeout: float = PATIENT
) -> AsyncIterator[tuple[FreezingProxy, Database]]:
    parts = conninfo_to_dict(url)
    proxy = proxy_type(str(parts["host"]), int(str(parts["port"])))
    async with proxy.listening(), database(with_port(url, proxy.port), secrets, 1, timeout) as used:
        try:
            yield proxy, used
        finally:
            proxy.thaw()


async def test_half_a_goodbye_is_enough(migrated_database_url: str, tmp_path: Path) -> None:
    async with behind(NoEnd, migrated_database_url, tmp_path) as (_, used):
        (old,) = await all_at_once(used, 1)
        pid = old.info.backend_pid
        assert end_sessions(migrated_database_url) >= 1
        await seen([old], MESSAGE)
        assert not shows(old, END)
        assert await block(used) != pid
        assert old.closed


async def notified(used: Database, url: str) -> Conn:
    """The pool's one connection listens, and a message waits on it."""
    async with used.connection() as conn:
        await conn.execute("LISTEN m12_86")
    observe(url, "SELECT pg_notify('m12_86', '')")
    await seen([conn], MESSAGE)
    return conn


async def test_whatever_waits_is_enough(migrated_database_url: str, tmp_path: Path) -> None:
    async with database(migrated_database_url, tmp_path, 1) as used:
        old = await notified(used, migrated_database_url)
        pid = old.info.backend_pid
        assert await block(used) != pid
        assert old.closed


async def test_a_path_that_then_freezes_is_a_pool_timeout(
    migrated_database_url: str, tmp_path: Path
) -> None:
    async with behind(FreezingProxy, migrated_database_url, tmp_path, 1.0) as (proxy, used):
        old = await notified(used, migrated_database_url)
        proxy.freeze()
        started = time.monotonic()
        with pytest.raises(PoolTimeout):
            await block(used)
        assert time.monotonic() - started < 6.0
        assert old.closed


async def test_when_every_look_finds_something_the_block_runs_after_max_size(
    migrated_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[Conn] = []

    def finds_something(conn: Conn) -> bool:
        looked.append(conn)
        return True

    async with database(migrated_database_url, tmp_path, 3, timeout=10.0) as used:
        monkeypatch.setattr(db, "_ended", finds_something)
        async with used.connection() as conn:
            await conn.execute("SELECT 1")
            assert conn not in looked
        assert len(looked) == 3
        assert all(thrown.closed for thrown in looked)


async def test_a_connection_closed_in_the_pool_is_not_handed_out(
    migrated_database_url: str, tmp_path: Path
) -> None:
    async with database(migrated_database_url, tmp_path, 1) as used:
        (old,) = await all_at_once(used, 1)
        await old.close()
        await block(used)
        await whole(used, 1)


# --- criterion 9: the pause between two attempts to connect ----------------------------------


class Attempts:
    """Counts the pool's attempts to connect, and how many run at the same time."""

    def __init__(self, used: Database) -> None:
        self.started = self.running = self.most_at_once = 0
        counts = self

        class Counted(psycopg.AsyncConnection[Any]):
            @classmethod
            async def connect(cls, *args: Any, **kwargs: Any) -> Any:
                counts.started += 1
                counts.running += 1
                counts.most_at_once = max(counts.most_at_once, counts.running)
                try:
                    return await super().connect(*args, **kwargs)
                finally:
                    counts.running -= 1

        used._pool.connection_class = Counted


def test_one_connection_is_tried_four_times_and_then_given_up() -> None:
    """With the pool's constant, by psycopg's own rule for the pauses, on a clock of the test."""
    attempt = AttemptWithBackoff(timeout=db.RECONNECT_SECONDS)
    now, tried = 0.0, 1
    while not attempt.time_to_give_up(now):
        attempt.update_delay(now)
        now += attempt.delay
        tried += 1
    assert tried == 4


async def test_the_pool_has_the_pause_of_the_database(
    migrated_database_url: str, tmp_path: Path
) -> None:
    async with database(migrated_database_url, tmp_path, 1) as used:
        assert used._pool.reconnect_timeout == db.RECONNECT_SECONDS == 5.0


async def test_places_are_given_up_and_one_attempt_at_a_time_begins_again(
    migrated_database_url: str, tmp_path: Path
) -> None:
    async with database(migrated_database_url, tmp_path, 10, timeout=5.0) as used:
        assert isinstance(used._pool.kwargs, dict)
        port = used._pool.kwargs["port"]
        conns = await all_at_once(used, 10)
        attempts = Attempts(used)
        with refuse_new_connections(used):
            assert end_sessions(migrated_database_url) >= 10
            await seen(conns)
            with pytest.raises(PoolTimeout):
                await block(used)
            await until(lambda: used._pool.get_stats()["pool_size"] == 0)
            assert attempts.started >= 10

            attempts.most_at_once = 0
            failed = await asyncio.gather(*(block(used) for _ in range(20)), return_exceptions=True)
            assert all(isinstance(error, PoolTimeout) for error in failed), failed
            assert attempts.most_at_once == 1

            await until(lambda: used._pool.get_stats()["pool_size"] == 0)
            tried = attempts.started
            await asyncio.sleep(2.5)  # longer than any pause; a slow machine tries no more
            assert attempts.started == tried  # nobody asks, nothing is tried
            # No attempt is under way and no place is held: none that was refused can still
            # give up its place after the next block has begun to wait.
            assert (attempts.running, used._pool.get_stats()["pool_size"]) == (0, 0)
            used._pool.kwargs["port"] = port
            await block(used)


# --- criterion 6: a cancellation at each step -----------------------------------------------


class Steps:
    """Await ``work``, counting its suspensions; at suspension ``cut`` the task that runs it is
    cancelled, right then. Steps of the event loop would not do: how many there are depends on how
    fast the server answers."""

    def __init__(self, work: Coroutine[Any, Any, Any], cut: int) -> None:
        self.work = work
        self.cut = cut
        self.count = 0

    def __await__(self) -> Generator[Any, Any, Any]:
        sent: Any = None
        thrown: BaseException | None = None
        while True:
            try:
                waits_for = self.work.send(sent) if thrown is None else self.work.throw(thrown)
            except StopIteration as done:
                return done.value
            self.count += 1
            if self.count == self.cut:
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
            try:
                sent, thrown = (yield waits_for), None
            except BaseException as error:
                sent, thrown = None, error


async def test_a_cancellation_at_any_step_loses_no_connection(
    migrated_database_url: str, tmp_path: Path
) -> None:
    size = 3
    async with database(migrated_database_url, tmp_path, size) as used:
        cut = 0
        while True:
            cut += 1
            await ended_pool(used, migrated_database_url, size)
            steps = Steps(block(used), cut)

            async def run(steps: Steps = steps) -> None:
                await steps

            task = asyncio.create_task(run())
            done, _ = await asyncio.wait({task}, timeout=HANG)
            assert done
            assert task.cancelled() == (steps.count >= cut), cut
            await whole(used, size)
            if not task.cancelled():
                task.result()
                break
        assert cut > size + 3  # each try, the wait for a new connection and the block itself
