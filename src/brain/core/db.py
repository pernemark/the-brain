"""PostgreSQL access: connection settings, an async pool and the readiness check.

The password comes only from the secret file ``database_password`` (``read_secret``). It is passed
to the driver as a keyword argument, never placed in a URL, an environment variable, a log line, a
``repr`` or an exception message. A failed connection raises :class:`DatabaseUnavailable`, which
names no host, user or password.

A connection goes back to the pool in a task of its own, which a cancellation of the run does not
reach (M12-64). ``psycopg_pool`` puts it back under a lock of its own, and a cancellation that meets
the wait for that lock leaves the connection in no list, while the pool goes on counting it. So the
pool's ``connection()`` is not used.

Nor does the pool look at a connection before it hands it out, so one that PostgreSQL ended while it
was idle, at a restart for one, would fail at its first statement. So its socket is looked at when
it is taken, and one on which anything waits is thrown away and the next taken (M12-86). Nothing is
read and the server is not asked. In an idle session the server sends something when it ends it, or
to a session that listens for notifications, which no session of the platform does.
"""

from __future__ import annotations

import asyncio
import select
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from brain.config import Settings, read_secret

DATABASE_SECRET = "database_password"
CHECK_TIMEOUT_SECONDS = 3.0
RETURN_TIMEOUT_SECONDS = 5.0
"""How long ``close`` waits for connections on their way back: what the pool gives its workers."""
RECONNECT_SECONDS = 5.0
"""How long the pool goes on replacing one connection. Its pauses double, and while every place is
taken by such attempts a request starts none of its own. After this the place is given up, and the
next request begins at once, so the pause while somebody asks stays about two seconds (M12-86)."""


class DatabaseUnavailable(Exception):
    """PostgreSQL could not be reached or did not answer. The message carries no connection data."""


def connection_kwargs(settings: Settings) -> dict[str, Any]:
    """Driver keyword arguments, including the password read from the secret file."""
    return {
        "host": settings.database_host,
        "port": settings.database_port,
        "dbname": settings.database_name,
        "user": settings.database_user,
        "password": read_secret(DATABASE_SECRET, settings).get_secret_value(),
        "connect_timeout": max(1, round(settings.database_connect_timeout)),
        "application_name": "brain",
    }


def _ended(conn: psycopg.AsyncConnection[Any]) -> bool:
    """Whether the idle ``conn`` is closed, or its server has sent something. Does not wait."""
    if conn.closed:
        return True
    socket = select.poll()
    socket.register(conn.fileno(), select.POLLIN)
    return bool(socket.poll(0))


class Database:
    """An async connection pool. Open it once at startup and close it at shutdown."""

    def __init__(self, settings: Settings) -> None:
        self._pool = AsyncConnectionPool(
            "",
            kwargs=connection_kwargs(settings),
            min_size=settings.database_pool_min,
            max_size=settings.database_pool_max,
            timeout=settings.database_connect_timeout,
            reconnect_timeout=RECONNECT_SECONDS,
            open=False,
        )
        self._returning: set[asyncio.Task[None]] = set()

    def __repr__(self) -> str:
        return "<Database>"

    async def open(self) -> None:
        await self._pool.open()

    async def close(self) -> None:
        """Wait for the connections on their way back, then close the pool."""
        try:
            async with asyncio.timeout(RETURN_TIMEOUT_SECONDS):
                while self._returning:
                    await asyncio.wait(self._returning)
        except TimeoutError:
            late = list(self._returning)
            for task in late:
                task.cancel()
            await asyncio.gather(*late, return_exceptions=True)
        await self._pool.close()

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        """A pooled connection; its transaction commits on success and rolls back on error.

        The connection is chosen here and never again: a session that ends inside the block is the
        block's error, and whoever holds a session lock is never moved to another session.
        """
        conn = await self._take()
        try:
            async with conn:
                yield conn
        finally:
            await self._give_back(conn)

    async def _take(self) -> psycopg.AsyncConnection[Any]:
        """A connection from the pool that has not ended. All tries together have the pool's one
        time-out; after ``max_size`` thrown away, the next is used as it comes."""
        timeout = self._pool.timeout
        deadline = time.monotonic() + timeout
        try:
            for _ in range(self._pool.max_size):
                conn = await self._pool.getconn(deadline - time.monotonic())
                if not _ended(conn):
                    return conn
                await conn.close()  # reads nothing and waits for nothing
                await self._give_back(conn)  # the pool replaces it
            return await self._pool.getconn(deadline - time.monotonic())
        except PoolTimeout:  # it would name what was left of the time-out
            raise PoolTimeout(f"couldn't get a connection after {timeout:.2f} sec") from None

    async def _give_back(self, conn: psycopg.AsyncConnection[Any]) -> None:
        """Wait until ``conn`` is back. A cancellation ends the wait, not the giving back."""
        task = asyncio.create_task(self._put_back(conn))
        self._returning.add(task)
        task.add_done_callback(self._returning.discard)
        await asyncio.shield(task)

    async def _put_back(self, conn: psycopg.AsyncConnection[Any]) -> None:
        try:
            if conn.info.transaction_status != TransactionStatus.IDLE:
                # ``putconn`` would send a ``ROLLBACK``, which nothing here could cut on a
                # frozen path. Closing asks the server nothing, and the pool replaces it.
                await conn.close()
            await self._pool.putconn(conn)
        except asyncio.CancelledError:  # ``close`` has waited long enough
            await conn.close()
            raise


async def ping(settings: Settings) -> bool:
    """Open a short-lived connection and run ``SELECT 1``. Raises :class:`DatabaseUnavailable`."""
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            conn = await psycopg.AsyncConnection.connect(**connection_kwargs(settings))
            async with conn:
                cursor = await conn.execute("SELECT 1")
                row = await cursor.fetchone()
    except (psycopg.Error, OSError, TimeoutError):
        raise DatabaseUnavailable("database unavailable") from None
    return row == (1,)


def database_check(settings: Settings) -> Callable[[], Awaitable[bool]]:
    """A readiness check that opens a fresh connection on every call (no lifecycle hook needed)."""

    async def check() -> bool:
        return await ping(settings)

    return check
