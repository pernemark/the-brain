"""The ``content_objects`` ledger: one row per blob in the content store (migration 0004).

Used by every ``ContentStore`` implementation, so the real store and the fake write the same rows,
and by the bucket check (``brain.core.content_check``), which reads it in pages and gives an object
without a row one.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any

import psycopg

from brain.core.content_store import BlobRef, validate_hash

# Opens a connection that commits when the block ends: ``Database.connection`` in the service.
ConnectionProvider = Callable[[], AbstractAsyncContextManager[psycopg.AsyncConnection[Any]]]
_FORGET = "DELETE FROM content_objects WHERE content_hash = %s"
# The media type of a row that the bucket check adds: the object does not say, and nothing reads it.
ADOPTED_MEDIA_TYPE = "application/octet-stream"
_log = logging.getLogger(__name__)
_RECORD = (
    "INSERT INTO content_objects (content_hash, size, media_type) VALUES (%s, %s, %s) "
    "ON CONFLICT (content_hash) DO UPDATE SET stored_at = now() RETURNING size"
)
_SIZE = "UPDATE content_objects SET size = %s WHERE content_hash = %s"
# `COLLATE "C"`: the pages are merged with a listing in byte order, whatever the database's locale.
_PAGE = (
    'SELECT content_hash, stored_at <= %s FROM content_objects WHERE content_hash COLLATE "C" > %s '
    'ORDER BY content_hash COLLATE "C" LIMIT %s'
)
_ADOPT = (
    "INSERT INTO content_objects (content_hash, size, media_type) VALUES (%s, %s, %s) "
    "ON CONFLICT (content_hash) DO NOTHING RETURNING 1"
)
_NAMED = (
    "SELECT EXISTS (SELECT 1 FROM asset_revisions WHERE content_hash = %s "
    "AND crawl_status <> 'removed'), "
    "EXISTS (SELECT 1 FROM extractions WHERE result_hash = %s) "
    "OR EXISTS (SELECT 1 FROM extraction_parts WHERE part_hash = %s)"
)


async def touch(connect: ConnectionProvider, content_hash: str) -> None:
    """Step 1 of a ``put``: make the blob's row young, if it has one, before the object is written.

    Waits while a purge holds the row, and finds no row once that purge has committed."""
    async with connect() as conn:
        await conn.execute(
            "UPDATE content_objects SET stored_at = now() WHERE content_hash = %s", (content_hash,)
        )


async def record(connect: ConnectionProvider, ref: BlobRef) -> None:
    """Step 3 of a ``put``: add the blob's row. A blob that already has one keeps it (the first
    media type stays) with ``stored_at`` set to now.

    A row that says another size gets the size of the bytes just written: the bucket check adopts an
    object with the size that the bucket lists, which is that of what was left of a cut one. In a
    second statement, only then: PostgreSQL asks for the right on every column that a statement
    names, so naming ``size`` above would make every ``put`` need it. And in a savepoint: before
    ``database_roles apply`` has given the worker that right, the ``put`` goes through and the size
    stays, for the next ``put`` of the bytes to set."""
    async with connect() as conn:
        cursor = await conn.execute(_RECORD, (ref.content_hash, ref.size, ref.media_type))
        row = await cursor.fetchone()
        assert row is not None  # the insert or the update gives back exactly one row
        if row[0] != ref.size:
            await _set_size(conn, ref)


async def _set_size(conn: psycopg.AsyncConnection[Any], ref: BlobRef) -> None:
    try:
        async with conn.transaction():
            await conn.execute(_SIZE, (ref.size, ref.content_hash))
    except psycopg.errors.InsufficientPrivilege:
        _log.warning("content_size_not_set")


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


async def ledger_page(
    conn: psycopg.AsyncConnection[Any], before: datetime, after: str, limit: int
) -> list[tuple[str, bool]]:
    """The next rows after ``after`` in the order of their hashes: the hash, and whether the blob
    was last put at or before ``before``."""
    cursor = await conn.execute(_PAGE, (before, after, limit))
    return [(str(content_hash), bool(old)) for content_hash, old in await cursor.fetchall()]


async def adopt(conn: psycopg.AsyncConnection[Any], content_hash: str, size: int) -> bool:
    """Add a row, stored now, for an object that has none; whether one was added. On ``conn``, in
    its caller's transaction."""
    validate_hash(content_hash)
    cursor = await conn.execute(_ADOPT, (content_hash, size, ADOPTED_MEDIA_TYPE))
    return await cursor.fetchone() is not None


async def named_by(conn: psycopg.AsyncConnection[Any], content_hash: str) -> tuple[bool, bool]:
    """Whether a revision names the blob as its source, and an extraction as its result or as a
    part of one: what the ``extract`` job makes again."""
    row = await (await conn.execute(_NAMED, (content_hash,) * 3)).fetchone()
    assert row is not None  # a SELECT of two EXISTS has exactly one row
    return bool(row[0]), bool(row[1])
