"""The check of the database roles for the console (``docs/work/M13-20.md`` decision 7): the
command's own, over the connection and in the snapshot of an operator's read.

The one module besides those of the command that takes anything from
``brain.operations.database_roles``, and only what checks: :func:`role_differences`, its refusal,
the form of a prefix and :func:`printable` (architecture rule ``database-grants``). What gives
rights is out of its reach, and so is the command's blocking form, which would hold up the event
loop.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import psycopg
from psycopg import sql

from brain.operations.database_roles import PREFIX, OldServer, printable, role_differences
from brain.operations.read_snapshot import Connection


class _Reader:
    """An asynchronous connection as the check wants it."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    @property
    def server_version(self) -> int:
        return self._conn.info.server_version

    async def rows(
        self, statement: bytes | sql.Composed, values: Sequence[Any] | dict[str, Any] | None = None
    ) -> list[tuple[Any, ...]]:
        cursor: psycopg.AsyncCursor[Any] = await self._conn.execute(statement, values)
        return [] if cursor.description is None else await cursor.fetchall()


def is_prefix(text: str) -> bool:
    return PREFIX.fullmatch(text) is not None


async def differences(conn: Connection, prefix: str) -> list[str] | None:
    """The lines that the command prints, none when there is no difference; None when the server is
    older than the check needs. ``conn`` is in the caller's transaction."""
    try:
        return [printable(each) for each in await role_differences(_Reader(conn), prefix)]
    except OldServer:
        return None
