"""One ``REPEATABLE READ READ ONLY`` snapshot on one connection (spec D5, D13; M03-3 note S3).

:func:`snapshot` is the only place in ``brain.api`` that opens a transaction. A run reads its
service identity, its entitlement, its scope and every catalog row inside it, so evidence, identity
and content all come from one snapshot of the database.

- A connection that is not ``IDLE`` is refused before anything is sent: the snapshot never nests
  in (as a savepoint) or joins a transaction someone else opened.
- Its first statement is ``SET TRANSACTION``; the second, ``SET LOCAL statement_timeout``, bounds
  every statement of the run on the server side (the run's hold bound, M12-10 decision 7). The
  value is formatted from a checked integer, never from a request. The next statement reads the
  three settings back and refuses unless they are ``repeatable read``, ``on`` and the bound. That
  read takes the snapshot, before any other read. ``SET LOCAL`` ends with the transaction.
- Nothing is assigned on the connection (no ``autocommit``, ``isolation_level`` or ``read_only``),
  so a pooled connection gives the next borrower exactly what it gave this one.
- The transaction always ends in a rollback and leaves the connection ``IDLE``. A ``commit()`` or
  ``rollback()`` inside the block raises (psycopg refuses them in a ``transaction()`` block).
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final

import psycopg
from psycopg.pq import TransactionStatus

Connection = psycopg.AsyncConnection[Any]

_SET: Final = b"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
_TIMEOUT: Final = b"SET LOCAL statement_timeout = %d"
_CHECK: Final = (
    b"SELECT current_setting('transaction_isolation'), current_setting('transaction_read_only'),"
    b" current_setting('statement_timeout')"
)
_EXPECTED: Final = ("repeatable read", "on")
MAX_STATEMENT_TIMEOUT_MS: Final = 300_000
# PostgreSQL shows a millisecond setting in the largest unit that divides it exactly.
_UNITS: Final = (("d", 86_400_000), ("h", 3_600_000), ("min", 60_000), ("s", 1_000))


class SnapshotUnavailable(Exception):
    """The connection cannot give a run its own read-only snapshot. Fixed text."""


def timeout_ms(seconds: float) -> int:
    """A run's hold bound in whole milliseconds (rounded up), as :func:`snapshot` takes it."""
    # Rounded to the microsecond first, so 1.1 s is 1100 ms, not 1101 (binary floating point).
    return math.ceil(round(seconds * 1000, 3))


def shown(milliseconds: int) -> str:
    """``statement_timeout`` as PostgreSQL's ``current_setting`` shows it (``1s``, ``1500ms``)."""
    for unit, size in _UNITS:
        if milliseconds % size == 0:
            return f"{milliseconds // size}{unit}"
    return f"{milliseconds}ms"


@asynccontextmanager
async def snapshot(conn: Connection, *, statement_timeout_ms: int) -> AsyncIterator[Connection]:
    """``conn`` inside one ``REPEATABLE READ READ ONLY`` transaction that is always rolled back,
    each of its statements bounded by ``statement_timeout_ms`` on the server."""
    bound = statement_timeout_ms
    if type(bound) is not int or not 1 <= bound <= MAX_STATEMENT_TIMEOUT_MS:
        raise SnapshotUnavailable("the statement time-out is not a valid bound")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise SnapshotUnavailable("the connection is not idle")
    async with conn.transaction(force_rollback=True):
        await conn.execute(_SET)
        await conn.execute(_TIMEOUT % bound)
        cursor = await conn.execute(_CHECK)
        row = await cursor.fetchone()
        if row is None or tuple(row) != (*_EXPECTED, shown(bound)):
            raise SnapshotUnavailable("the transaction is not a read-only snapshot")
        yield conn
