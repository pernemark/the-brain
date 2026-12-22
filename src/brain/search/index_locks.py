"""The session advisory locks of the document index (``docs/work/M08-3.md`` 6).

One job per source at a time writes. A lock is released in ``finally`` and with the session.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import AsyncIterator
from typing import Final
from uuid import UUID

import psycopg

from brain.search import index_ledger as ledger
from brain.search.search_errors import IndexBusy

LOCK_TIMEOUT_SECONDS: Final = 30.0
_LOCK_DOMAIN: Final = b"brain-search-index\x00"


def lock_key(source_id: UUID) -> int:
    """The advisory lock of a source's index job: 64 signed bits."""
    digest = hashlib.sha256(_LOCK_DOMAIN + source_id.bytes).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextlib.asynccontextmanager
async def source_lock(conn: ledger.Conn, source_id: UUID) -> AsyncIterator[None]:
    key = lock_key(source_id)
    busy = False
    try:
        try:
            async with conn.transaction():
                await conn.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (f"{round(LOCK_TIMEOUT_SECONDS * 1000)}ms",),
                )
                await conn.execute("SELECT pg_advisory_lock(%s)", (key,))
        except psycopg.errors.LockNotAvailable:
            busy = True
        if busy:
            raise IndexBusy
        yield
    finally:
        if not busy:
            try:
                async with conn.transaction():
                    await conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
            except psycopg.Error:
                await conn.close()  # the lock goes with the session, never back to the pool
