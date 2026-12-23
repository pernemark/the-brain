"""One READ COMMITTED transaction per write of the console, on one connection
(``docs/work/M13-6.md`` decision 6).

The rules of ``read_snapshot``, with two differences: the transaction commits, and it reads the
newest state after every lock, which ``onboard``, ``secret_bindings`` and ``jobs.enqueue`` need.

- A connection that is not ``IDLE`` is refused before anything is sent. In a transaction of
  somebody else ours would be a savepoint, and "committed" would not be true.
- The isolation level, the access mode and the time-out are stated for this transaction only, then
  read back. The time-out bounds each statement on the server, a wait for a lock included.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final

from psycopg.pq import TransactionStatus

from brain.operations.read_snapshot import MAX_TIMEOUT_SECONDS, Connection, shown

_SET: Final = b"SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ WRITE"
_TIMEOUT: Final = b"SET LOCAL statement_timeout = %d"
_CHECK: Final = (
    b"SELECT current_setting('transaction_isolation'), current_setting('transaction_read_only'),"
    b" current_setting('statement_timeout')"
)
_EXPECTED: Final = ("read committed", "off")


class TransactionUnavailable(Exception):
    """The connection cannot give a write its own transaction. Fixed text."""


@asynccontextmanager
async def write_transaction(conn: Connection, *, timeout_seconds: int) -> AsyncIterator[Connection]:
    """``conn`` inside one transaction, committed when the block ends and rolled back when it
    raises. The commit has returned when this does."""
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise TransactionUnavailable("the statement time-out is not a valid bound")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise TransactionUnavailable("the connection is not idle")
    async with conn.transaction():
        await conn.execute(_SET)
        await conn.execute(_TIMEOUT % (timeout_seconds * 1000))
        cursor = await conn.execute(_CHECK)
        row = await cursor.fetchone()
        if row is None or tuple(row) != (*_EXPECTED, shown(timeout_seconds)):
            raise TransactionUnavailable("the transaction is not the stated one")
        yield conn
