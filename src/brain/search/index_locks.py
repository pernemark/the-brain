"""The session advisory locks of the document index (``docs/work/M08-9.md`` 2).

- the **source** lock: one index job per source at a time writes (M08-3);
- the **index** lock: every index job holds it shared, a rebuild exclusively, so no job writes
  while the index is rebuilt. Anything else that writes to the index takes it shared too;
- the **code** lock: one code index job per source at a time (M08-5); it is apart from the others;
- the **create** lock: only one job creates a missing index;
- the **rebuild** lock: one rebuild or check at a time.

Each is released in ``finally`` and with the session; a failed unlock closes the connection.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import AsyncIterator
from typing import Final
from uuid import UUID

import psycopg

from brain.search import index_ledger as ledger
from brain.search.search_errors import IndexBusy, RebuildBusy

LOCK_TIMEOUT_SECONDS: Final = 30.0
_SOURCE_DOMAIN: Final = b"brain-search-index\x00"
_CODE_DOMAIN: Final = b"brain-code-index\x00"


def _key(domain: bytes) -> int:
    """64 signed bits from the SHA-256 of ``domain``."""
    return int.from_bytes(hashlib.sha256(domain).digest()[:8], "big", signed=True)


INDEX_LOCK: Final = _key(b"brain-search-index-lock\x00")
CREATE_LOCK: Final = _key(b"brain-search-index-create\x00")
REBUILD_LOCK: Final = _key(b"brain-search-index-rebuild\x00")


def lock_key(source_id: UUID) -> int:
    """The advisory lock of a source's index job."""
    return _key(_SOURCE_DOMAIN + source_id.bytes)


async def _unlock(conn: ledger.Conn, key: int, *, shared: bool = False) -> None:
    function = "pg_advisory_unlock_shared" if shared else "pg_advisory_unlock"
    try:
        async with conn.transaction():
            await conn.execute(f"SELECT {function}(%s)".encode(), (key,))
    except psycopg.Error:
        await conn.close()  # the lock goes with the session, never back to the pool


@contextlib.asynccontextmanager
async def _waited(conn: ledger.Conn, key: int, seconds: float) -> AsyncIterator[None]:
    """``key`` exclusively, or ``IndexBusy`` after ``seconds``."""
    busy = False
    try:
        try:
            async with conn.transaction():
                await conn.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (f"{max(1, round(seconds * 1000))}ms",),  # 0 would wait for ever
                )
                await conn.execute("SELECT pg_advisory_lock(%s)", (key,))
        except psycopg.errors.LockNotAvailable:
            busy = True
        if busy:
            raise IndexBusy
        yield
    finally:
        if not busy:
            await _unlock(conn, key)


def source_lock(conn: ledger.Conn, source_id: UUID) -> contextlib.AbstractAsyncContextManager[None]:
    return _waited(conn, lock_key(source_id), LOCK_TIMEOUT_SECONDS)


def code_lock(conn: ledger.Conn, source_id: UUID) -> contextlib.AbstractAsyncContextManager[None]:
    return _waited(conn, _key(_CODE_DOMAIN + source_id.bytes), LOCK_TIMEOUT_SECONDS)


def create_lock(conn: ledger.Conn) -> contextlib.AbstractAsyncContextManager[None]:
    return _waited(conn, CREATE_LOCK, LOCK_TIMEOUT_SECONDS)


def index_lock(conn: ledger.Conn, wait: float) -> contextlib.AbstractAsyncContextManager[None]:
    """The index lock exclusively. While this waits, no job is granted it shared."""
    return _waited(conn, INDEX_LOCK, wait)


@contextlib.asynccontextmanager
async def shared_index_lock(conn: ledger.Conn) -> AsyncIterator[bool]:
    """The index lock shared, without waiting; yields whether it was granted."""
    granted = False
    try:
        async with conn.transaction():
            cursor = await conn.execute("SELECT pg_try_advisory_lock_shared(%s)", (INDEX_LOCK,))
            row = await cursor.fetchone()
        granted = row is not None and row[0] is True
        yield granted
    finally:
        if granted:
            await _unlock(conn, INDEX_LOCK, shared=True)


@contextlib.asynccontextmanager
async def rebuild_lock(conn: ledger.Conn) -> AsyncIterator[None]:
    """The rebuild lock without waiting, or ``RebuildBusy``."""
    granted = False
    try:
        async with conn.transaction():
            cursor = await conn.execute("SELECT pg_try_advisory_lock(%s)", (REBUILD_LOCK,))
            row = await cursor.fetchone()
        granted = row is not None and row[0] is True
        if not granted:
            raise RebuildBusy
        yield
    finally:
        if granted:
            await _unlock(conn, REBUILD_LOCK)
