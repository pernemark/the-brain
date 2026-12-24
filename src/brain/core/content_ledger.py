"""The ``content_objects`` ledger: one row per blob in the content store (migration 0004).

Used by every ``ContentStore`` implementation, so the real store and the fake write the same rows.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import psycopg

from brain.core.content_store import BlobRef, validate_hash

# Opens a connection that commits when the block ends: ``Database.connection`` in the service.
ConnectionProvider = Callable[[], AbstractAsyncContextManager[psycopg.AsyncConnection[Any]]]
_FORGET = "DELETE FROM content_objects WHERE content_hash = %s"


async def touch(connect: ConnectionProvider, content_hash: str) -> None:
    """Step 1 of a ``put``: make the blob's row young, if it has one, before the object is written.

    Waits while a purge holds the row, and finds no row once that purge has committed."""
    async with connect() as conn:
        await conn.execute(
            "UPDATE content_objects SET stored_at = now() WHERE content_hash = %s", (content_hash,)
        )


async def record(connect: ConnectionProvider, ref: BlobRef) -> None:
    """Step 3 of a ``put``: add the blob's row. A blob that already has one keeps it (the first
    media type stays) with ``stored_at`` set to now."""
    async with connect() as conn:
        await conn.execute(
            "INSERT INTO content_objects (content_hash, size, media_type) VALUES (%s, %s, %s) "
            "ON CONFLICT (content_hash) DO UPDATE SET stored_at = now()",
            (ref.content_hash, ref.size, ref.media_type),
        )


async def forget(
    connect: ConnectionProvider,
    content_hash: str,
    conn: psycopg.AsyncConnection[Any] | None = None,
) -> None:
    """Remove the blob's row, if any: on ``conn``, in its caller's transaction, when given."""
    validate_hash(content_hash)
    if conn is not None:
        await conn.execute(_FORGET, (content_hash,))
        return
    async with connect() as own:
        await own.execute(_FORGET, (content_hash,))
