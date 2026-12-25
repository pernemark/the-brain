"""The session advisory locks of the document index (``docs/work/M08-9.md`` 2).

- the **source** lock: one index job per source at a time writes (M08-3);
- the **index** lock: every index job holds it shared, a rebuild exclusively, so no job writes
  while the index is rebuilt. Anything else that writes to the index takes it shared too;
- the **code** lock: one code index job per source at a time (M08-5); it is apart from the others;
- the **create** lock: only one job creates a missing index;
- the **rebuild** lock: one rebuild or check at a time.

Each is released in ``finally`` and with the session, on one way out for all six
(``docs/work/M12-89.md``). From the moment the statement that takes a lock is sent it counts as
held, until the answer says no; and a connection whose unlock does not come to its end, for a
cancellation too, is closed: the lock goes with the session and never back to the pool.

So an unlock is sometimes sent for a lock that was not granted, which does no harm only because
**no session takes the same key twice**: whoever nests one gives the outer lock back with it.
Closing gives up **every** lock of the session, and the locks are nested on one connection. A
cancellation that meets an inner unlock frees the outer lock while the outer block still unwinds,
so **a block that holds an outer lock does no work after a cancellation**: no ``finally`` and no
``except BaseException`` that writes.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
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


@dataclass
class _Answer:
    refused: bool = False  # the server said no; anything else counts as held


async def _unlock(conn: ledger.Conn, key: int, *, shared: bool) -> None:
    """Give ``key`` back, or close the connection; a cancellation is passed on."""
    function = "pg_advisory_unlock_shared" if shared else "pg_advisory_unlock"
    given = False
    try:
        with contextlib.suppress(psycopg.Error):
            async with conn.transaction():
                await conn.execute(f"SELECT {function}(%s)".encode(), (key,))
            given = True
    finally:
        if not given:
            await conn.close()  # asks the server nothing; the pool replaces the connection


@contextlib.asynccontextmanager
async def _given_back(
    conn: ledger.Conn, key: int, *, shared: bool = False
) -> AsyncIterator[_Answer]:
    """The way out of every lock. The block takes ``key`` and does the work under it, so the unlock
    begins when the work has ended."""
    answer = _Answer()
    try:
        yield answer
    finally:
        if not answer.refused:
            await _unlock(conn, key, shared=shared)


@contextlib.asynccontextmanager
async def _waited(conn: ledger.Conn, key: int, seconds: float) -> AsyncIterator[None]:
    """``key`` exclusively, or ``IndexBusy`` after ``seconds``."""
    async with _given_back(conn, key) as answer:
        try:
            async with conn.transaction():
                await conn.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (f"{max(1, round(seconds * 1000))}ms",),  # 0 would wait for ever
                )
                try:
                    await conn.execute("SELECT pg_advisory_lock(%s)", (key,))
                except psycopg.errors.LockNotAvailable:
                    answer.refused = True  # before the rollback, which can be cancelled
                    raise
        except psycopg.errors.LockNotAvailable:
            raise IndexBusy from None
        yield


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
    async with _given_back(conn, INDEX_LOCK, shared=True) as answer:
        async with conn.transaction():
            cursor = await conn.execute("SELECT pg_try_advisory_lock_shared(%s)", (INDEX_LOCK,))
            row = await cursor.fetchone()
            answer.refused = row is None or row[0] is not True
        yield not answer.refused


@contextlib.asynccontextmanager
async def rebuild_lock(conn: ledger.Conn) -> AsyncIterator[None]:
    """The rebuild lock without waiting, or ``RebuildBusy``."""
    async with _given_back(conn, REBUILD_LOCK) as answer:
        async with conn.transaction():
            cursor = await conn.execute("SELECT pg_try_advisory_lock(%s)", (REBUILD_LOCK,))
            row = await cursor.fetchone()
            answer.refused = row is None or row[0] is not True
        if answer.refused:
            raise RebuildBusy
        yield
