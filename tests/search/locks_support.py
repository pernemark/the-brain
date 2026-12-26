"""Cancel a task at a chosen suspension of its own coroutine, on a real ``Database``, and look at
what it left in PostgreSQL (M12-89). Synthetic data only.

A step is a suspension of the task's coroutine, counted here and cancelled right then. Steps of the
event loop would not do: how many there are depends on how fast the server answers.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine, Generator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict

from brain.config import Settings
from brain.core.db import Database

Conn = psycopg.AsyncConnection[Any]

HANG = 60.0
"""A guard against a test that would wait for ever; nothing is decided by it."""


class Steps:
    """Await ``work``, counting its suspensions; at each of those in ``cuts`` the task that runs it
    is cancelled, and ``at_cut`` is told."""

    def __init__(
        self,
        work: Coroutine[Any, Any, Any],
        cuts: frozenset[int],
        at_cut: Callable[[], None] = lambda: None,
    ) -> None:
        self.work = work
        self.cuts = cuts
        self.at_cut = at_cut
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
            if self.count in self.cuts:
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
                self.at_cut()
            try:
                sent, thrown = (yield waits_for), None
            except BaseException as error:
                sent, thrown = None, error


@asynccontextmanager
async def database(url: str, secrets: Path, size: int = 1) -> AsyncIterator[Database]:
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
    )
    opened = Database(settings)
    await opened.open()
    try:
        await opened._pool.wait()
        yield opened
    finally:
        await opened.close()


class Observer:
    """Another session, which answers at once: it adds no step to the task under test."""

    def __init__(self, url: str) -> None:
        self.conn = psycopg.connect(url, autocommit=True)

    def one(self, query: str, *params: object) -> Any:
        row = self.conn.execute(query.encode(), params or None).fetchone()
        assert row is not None
        return row[0]

    def free(self, key: int) -> bool:
        """Whether this session can take ``key`` now; it is given back at once."""
        granted = bool(self.one("SELECT pg_try_advisory_lock(%s)", key))
        if granted:
            self.one("SELECT pg_advisory_unlock(%s)", key)
        return granted

    async def until(self, true: Callable[[], object]) -> None:
        async with asyncio.timeout(HANG):
            while not true():
                await asyncio.sleep(0.005)

    async def gone(self, pid: int) -> None:
        """Wait until the session ``pid`` has ended. The server can still carry out a statement
        that was sent before its connection was closed, and holds the lock for that moment."""
        await self.until(
            lambda: self.one("SELECT count(*) FROM pg_stat_activity WHERE pid = %s", pid) == 0
        )

    def close(self) -> None:
        self.conn.close()


OWN_LOCKS = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"


HELD = (
    "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
    "WHERE l.locktype = 'advisory' AND d.datname = current_database()"
)
"""The advisory locks of this database alone: those of another test are not its matter."""


async def own_locks(conn: Conn) -> int:
    row = await (await conn.execute(OWN_LOCKS)).fetchone()
    assert row is not None
    return int(row[0])
