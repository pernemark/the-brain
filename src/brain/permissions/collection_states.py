"""The retired state of a collection: the only writer of ``collections.retired_at`` (M12-12).

A retired collection's items are invisible in every permission decision: the evaluator reads them
as deleted (``brain.permissions.evaluator``, spec D5, D9, D13). Retiring deletes nothing and keeps
coverage; reinstating clears the state, and the items show again on their fresh evidence.

These functions are operator-only, unfiltered reads and writes of the catalog: no subject, scope
or decision. Only ``brain.operations``, ``brain.testing`` and ``brain.permissions`` may reach them
(rule ``collection-states`` of ``tests/test_architecture.py``). Each runs in a savepoint of the
caller's transaction (``conn.transaction()``) and never commits, rolls back the caller's
transaction or opens a connection. Arguments are checked before any query, with a fixed
``ValueError`` text that holds no argument. Nothing is logged; database errors propagate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg

Conn = psycopg.AsyncConnection[Any]

MAX_LIMIT = 1000
INVALID = "invalid argument for a collection state"

_COLUMNS = "c.id, c.source_id, s.name, c.external_id, c.name, c.retired_at"
_FIND = (
    f"SELECT {_COLUMNS} FROM collections c JOIN sources s ON s.id = c.source_id "
    "WHERE s.name = %s AND c.external_id = %s"
)
_LIST = (
    f"SELECT {_COLUMNS} FROM collections c JOIN sources s ON s.id = c.source_id "
    'WHERE s.name = %s AND (%s::text IS NULL OR c.external_id COLLATE "C" > %s::text) '
    'ORDER BY c.external_id COLLATE "C" LIMIT %s'
)
_RETIRE = (
    "UPDATE collections SET retired_at = coalesce(retired_at, clock_timestamp()) "
    "WHERE id = %s RETURNING retired_at"
)
_LOCK = "SELECT retired_at FROM collections WHERE id = %s FOR UPDATE"
_REINSTATE = "UPDATE collections SET retired_at = NULL WHERE id = %s"


@dataclass(frozen=True)
class CollectionState:
    """One collection and its state. ``retired_at`` is ``None`` for a live collection."""

    id: UUID
    source_id: UUID
    source_name: str
    external_id: str
    name: str
    retired_at: datetime | None


def _utc(value: datetime | None) -> datetime | None:
    return None if value is None else value.astimezone(UTC)


def _state(row: tuple[Any, ...]) -> CollectionState:
    collection_id, source_id, source_name, external_id, name, retired = row
    return CollectionState(collection_id, source_id, source_name, external_id, name, _utc(retired))


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError(INVALID)


async def find(conn: Conn, source_name: str, external_id: str) -> CollectionState | None:
    """The collection ``external_id`` of the source named ``source_name``, by exact equality of
    both strings; ``None`` when the source or the collection does not exist."""
    _require(type(source_name) is str and type(external_id) is str)
    async with conn.transaction():
        cursor = await conn.execute(_FIND.encode(), (source_name, external_id))
        row = await cursor.fetchone()
    return None if row is None else _state(row)


async def list_for_source(
    conn: Conn, source_name: str, *, after: str | None = None, limit: int = 100
) -> list[CollectionState]:
    """At most ``limit`` collections of the source named ``source_name`` whose external id comes
    strictly after ``after``, in code-point order (``COLLATE "C"``). Empty for an unknown
    source."""
    _require(type(source_name) is str and (after is None or type(after) is str))
    _require(type(limit) is int and 1 <= limit <= MAX_LIMIT)
    async with conn.transaction():
        cursor = await conn.execute(_LIST.encode(), (source_name, after, after, limit))
        rows = await cursor.fetchall()
    return [_state(row) for row in rows]


async def retire(conn: Conn, collection_id: UUID) -> datetime | None:
    """Retire the collection: its items become invisible to every decision. Returns the time now
    stored (that of the first retire), ``None`` for an unknown id.

    The row is locked first, and the clock is read after that: whoever held the row has committed
    by then, so what it wrote for an item is dated before the retirement (``docs/work/M12-96.md``
    decision 1). One ``UPDATE`` would work out its values before it waits."""
    _require(type(collection_id) is UUID)
    async with conn.transaction():
        await conn.execute(_LOCK.encode(), (collection_id,))
        cursor = await conn.execute(_RETIRE.encode(), (collection_id,))
        row = await cursor.fetchone()
    return None if row is None else _utc(row[0])


async def reinstate(conn: Conn, collection_id: UUID) -> bool | None:
    """Make the collection live again. ``True`` when it was retired, ``False`` when it was live,
    ``None`` for an unknown id. The old state is read under the row's lock."""
    _require(type(collection_id) is UUID)
    async with conn.transaction():
        cursor = await conn.execute(_LOCK.encode(), (collection_id,))
        row = await cursor.fetchone()
        if row is None:
            return None
        await conn.execute(_REINSTATE.encode(), (collection_id,))
    return row[0] is not None
