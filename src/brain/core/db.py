"""PostgreSQL access: connection settings, an async pool and the readiness check.

The password comes only from the secret file ``database_password`` (``read_secret``). It is passed
to the driver as a keyword argument, never placed in a URL, an environment variable, a log line, a
``repr`` or an exception message. A failed connection raises :class:`DatabaseUnavailable`, which
names no host, user or password.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings, read_secret

DATABASE_SECRET = "database_password"
CHECK_TIMEOUT_SECONDS = 3.0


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


class Database:
    """An async connection pool. Open it once at startup and close it at shutdown."""

    def __init__(self, settings: Settings) -> None:
        self._pool = AsyncConnectionPool(
            "",
            kwargs=connection_kwargs(settings),
            min_size=settings.database_pool_min,
            max_size=settings.database_pool_max,
            timeout=settings.database_connect_timeout,
            open=False,
        )

    def __repr__(self) -> str:
        return "<Database>"

    async def open(self) -> None:
        await self._pool.open()

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        """A pooled connection; its transaction commits on success and rolls back on error."""
        async with self._pool.connection() as conn:
            yield conn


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
