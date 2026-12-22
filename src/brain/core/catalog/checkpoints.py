"""The source's checkpoint row and its lock (``sync_checkpoints``, migration 0006).

``lock`` makes sure the row exists (``INSERT ... ON CONFLICT DO NOTHING``) and locks it with
``SELECT ... FOR UPDATE`` before it reads the checkpoint: the value returned is the last committed
one, and two syncs, or a sync and a reconcile, of one source serialise on this row. Lock order
everywhere: this row first, then asset rows. It must run at READ COMMITTED (the default; never
REPEATABLE READ or SERIALIZABLE, where the lock would raise a serialization error instead of
seeing what the previous holder committed). There is no ``lock_timeout``: a waiter waits as long
as the holder's transaction.

A row inserted only to be locked has a NULL checkpoint, which means "no checkpoint": the next
sync calls ``changes`` with none (a backfill), so a reconcile that inserted the row never turns
the first sync into an incremental one.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb


async def lock(conn: psycopg.AsyncConnection[Any], source_id: UUID, now: datetime) -> str | None:
    """Insert the row if missing, lock it, and return the committed checkpoint (None: none)."""
    await conn.execute(
        "INSERT INTO sync_checkpoints (source_id, updated_at) VALUES (%s, %s) "
        "ON CONFLICT (source_id) DO NOTHING",
        (source_id, now),
    )
    cursor = await conn.execute(
        "SELECT checkpoint FROM sync_checkpoints WHERE source_id = %s FOR UPDATE", (source_id,)
    )
    row = await cursor.fetchone()
    assert row is not None  # inserted above, or already there
    return None if row[0] is None else str(row[0])


async def save(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    value: str,
    now: datetime,
    *,
    pass_partial: bool | None = None,
) -> None:
    """Move the checkpoint. The caller holds the lock and commits it with the items it covers.
    ``pass_partial`` (migration 0018) is written with it; None leaves it as it is."""
    await conn.execute(
        "UPDATE sync_checkpoints SET checkpoint = %s, updated_at = %s, "
        "pass_partial = COALESCE(%s, pass_partial) WHERE source_id = %s",
        (Jsonb(value), now, pass_partial, source_id),
    )


async def pass_partial(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> bool:
    """Whether a committed batch of the sync pass in progress was partial. The caller holds the
    lock, so the row exists."""
    cursor = await conn.execute(
        "SELECT pass_partial FROM sync_checkpoints WHERE source_id = %s", (source_id,)
    )
    row = await cursor.fetchone()
    assert row is not None  # the caller locked it
    return bool(row[0])


async def peek(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> str | None:
    """The committed checkpoint without a lock (to name a run ``backfill`` or ``incremental``;
    never to decide what to read: ``lock`` does that)."""
    cursor = await conn.execute(
        "SELECT checkpoint FROM sync_checkpoints WHERE source_id = %s", (source_id,)
    )
    row = await cursor.fetchone()
    return None if row is None or row[0] is None else str(row[0])
