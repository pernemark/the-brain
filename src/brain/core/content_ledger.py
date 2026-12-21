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


async def record(connect: ConnectionProvider, ref: BlobRef) -> None:
    """Add the blob's row. A blob that already has one keeps it (the first media type stays)."""
    async with connect() as conn:
        await conn.execute(
            "INSERT INTO content_objects (content_hash, size, media_type) VALUES (%s, %s, %s) "
            "ON CONFLICT (content_hash) DO NOTHING",
            (ref.content_hash, ref.size, ref.media_type),
        )


async def forget(connect: ConnectionProvider, content_hash: str) -> None:
    """Remove the blob's row, if any."""
    validate_hash(content_hash)
    async with connect() as conn:
        await conn.execute("DELETE FROM content_objects WHERE content_hash = %s", (content_hash,))
