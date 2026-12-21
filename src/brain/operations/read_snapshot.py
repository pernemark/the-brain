"""One ``REPEATABLE READ READ ONLY`` snapshot per scrape, on one connection (M12-1 decision 4).

The operator check (``service_identities.load``) and every metric query of a scrape run inside
:func:`read_snapshot`, so they all see one state of the catalog. The rules are those of
``brain.api.snapshot``, repeated here because ``brain.operations`` never imports ``brain.api``
(``docs/work/M09-1.md`` decision 4; moving both into ``brain.core`` is a follow-up):

- a connection that is not ``IDLE`` is refused before anything is sent, so the snapshot never
  nests in or joins someone else's transaction;
- the first statement is ``SET TRANSACTION``, the second ``SET LOCAL statement_timeout`` (formatted
  from a checked integer), and the third reads the three settings back and refuses unless they are
  ``repeatable read``, ``on`` and the bound; that read takes the snapshot;
- nothing is assigned on the connection (no ``autocommit``, ``isolation_level`` or ``read_only``);
- the transaction always ends in a rollback, so ``SET LOCAL`` ends with it and the connection goes
  back to the pool ``IDLE`` and unchanged.
"""

from __future__ import annotations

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
# The operator timeout is whole seconds, from 1 to 120 (``Settings.operator_timeout_seconds``).
MAX_TIMEOUT_SECONDS: Final = 120


class SnapshotUnavailable(Exception):
    """The connection cannot give a scrape its own read-only snapshot. Fixed text."""


def shown(seconds: int) -> str:
    """``statement_timeout`` as ``current_setting`` shows whole seconds (``10s``, ``2min``)."""
    return f"{seconds // 60}min" if seconds % 60 == 0 else f"{seconds}s"


@asynccontextmanager
async def read_snapshot(conn: Connection, *, timeout_seconds: int) -> AsyncIterator[Connection]:
    """``conn`` inside one ``REPEATABLE READ READ ONLY`` transaction that is always rolled back,
    each statement bounded on the server by ``timeout_seconds``."""
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise SnapshotUnavailable("the statement time-out is not a valid bound")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise SnapshotUnavailable("the connection is not idle")
    async with conn.transaction(force_rollback=True):
        await conn.execute(_SET)
        await conn.execute(_TIMEOUT % (timeout_seconds * 1000))
        cursor = await conn.execute(_CHECK)
        row = await cursor.fetchone()
        if row is None or tuple(row) != (*_EXPECTED, shown(timeout_seconds)):
            raise SnapshotUnavailable("the transaction is not a read-only snapshot")
        yield conn
