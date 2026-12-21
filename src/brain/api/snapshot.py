"""One ``REPEATABLE READ READ ONLY`` snapshot on one connection (spec D5, D13; M03-3 note S3).

:func:`snapshot` is the only place in ``brain.api`` that opens a transaction. A run reads its
service identity, its entitlement, its scope and every catalog row inside it, so evidence, identity
and content all come from one snapshot of the database.

- A connection that is not ``IDLE`` is refused before anything is sent: the snapshot never nests
  in (as a savepoint) or joins a transaction someone else opened.
- Its first statement is ``SET TRANSACTION``; the next reads both settings back and refuses unless
  they are ``repeatable read`` and ``on``. That read takes the snapshot, before any other read.
- Nothing is assigned on the connection (no ``autocommit``, ``isolation_level`` or ``read_only``),
  so a pooled connection gives the next borrower exactly what it gave this one.
- The transaction always ends in a rollback and leaves the connection ``IDLE``. A ``commit()`` or
  ``rollback()`` inside the block raises (psycopg refuses them in a ``transaction()`` block).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final

import psycopg
from psycopg.pq import TransactionStatus

Connection = psycopg.AsyncConnection[Any]

_SET: Final = b"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
_CHECK: Final = (
    b"SELECT current_setting('transaction_isolation'), current_setting('transaction_read_only')"
)
_EXPECTED: Final = ("repeatable read", "on")


class SnapshotUnavailable(Exception):
    """The connection cannot give a run its own read-only snapshot. Fixed text."""


@asynccontextmanager
async def snapshot(conn: Connection) -> AsyncIterator[Connection]:
    """``conn`` inside one ``REPEATABLE READ READ ONLY`` transaction that is always rolled back."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise SnapshotUnavailable("the connection is not idle")
    async with conn.transaction(force_rollback=True):
        await conn.execute(_SET)
        cursor = await conn.execute(_CHECK)
        row = await cursor.fetchone()
        if row is None or tuple(row) != _EXPECTED:
            raise SnapshotUnavailable("the transaction is not a read-only snapshot")
        yield conn
