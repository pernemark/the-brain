"""The emptied revision row: what an operator's removal of an earlier revision reads and writes in
``asset_revisions`` (``docs/work/M12-111.md`` decisions 1, 2 and 4).

A ``removed`` row keeps its id, its item and its source revision, and loses the media type, the
owner and the link; no reader of content takes it for ``fetched``. Its content hash stays until
the stored bytes are gone or another row names them, and it is no reference to a blob meanwhile
(``content_purge``). A job that took a revision before it was removed can still write what it made
of it, so the removal asks for such jobs first (:func:`running_job`, M12-130). Nothing here reads
content or decides who may see it.

Every write runs in the caller's transaction, which holds the item (``catalog.purge.hold``), but
:func:`clear_hash`, which changes only a row that is still ``removed`` with that hash.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

Conn = psycopg.AsyncConnection[Any]

REASON = "removed_by_operator"

_SOURCE = "SELECT id, connector_type, enabled FROM sources WHERE "
_BY_NAME = _SOURCE + "name = %s"
_BY_ID = _SOURCE + "id = %s"
_ITEM = "SELECT id, current_revision_id FROM assets WHERE source_id = %s AND external_id = %s"
_LIST = (
    "SELECT r.id, r.source_revision, r.fetched_at, r.crawl_status, r.content_hash, "
    "(SELECT count(*) FROM asset_revisions o WHERE o.content_hash = r.content_hash "
    "AND o.crawl_status = 'fetched' AND o.id <> r.id) "
    "FROM asset_revisions r WHERE r.asset_id = %s AND r.crawl_status IN ('fetched', 'removed') "
    "ORDER BY r.content_hash IS NULL, r.fetched_at, r.id"
)
_HELD_ELSEWHERE = (
    "SELECT count(*) FROM asset_revisions WHERE content_hash = ANY(%(hashes)s) "
    "AND crawl_status = 'fetched' AND NOT id = ANY(%(ids)s)"
)
_EMPTY = (
    "UPDATE asset_revisions SET crawl_status = 'removed', media_type = NULL, owner = NULL, "
    "canonical_url = NULL, reason = %s WHERE id = ANY(%s) AND crawl_status = 'fetched'"
)
_NEEDED = (
    "SELECT EXISTS (SELECT 1 FROM asset_revisions WHERE content_hash = %s "
    "AND crawl_status <> 'removed')"
)
_CLEAR = (
    "UPDATE asset_revisions SET content_hash = NULL WHERE id = ANY(%s) "
    "AND crawl_status = 'removed' AND content_hash = %s"
)
# Whatever its lease says: a handler writes on until the next beat that tells it the lease is lost.
_RUNNING = (
    "SELECT j.kind FROM jobs j WHERE j.state = 'running' AND j.kind = ANY(%(kinds)s) "
    "AND j.payload->>'source_id' IN (SELECT a.source_id::text FROM assets a "
    "JOIN asset_revisions r ON r.asset_id = a.id WHERE r.content_hash = %(hash)s) "
    "ORDER BY array_position(%(kinds)s::text[], j.kind) LIMIT 1"
)
_MAY_SIZE = "SELECT has_table_privilege('content_objects', 'SELECT')"
_STORED = "SELECT content_hash, size FROM content_objects WHERE content_hash = ANY(%s)"
_NEWEST = "SELECT max(stored_at) FROM content_objects WHERE content_hash = ANY(%s)"


@dataclass(frozen=True, slots=True)
class Source:
    id: UUID
    connector_type: str
    enabled: bool


@dataclass(frozen=True, slots=True)
class Item:
    asset_id: UUID
    current_revision_id: UUID | None


@dataclass(frozen=True, slots=True, repr=False)
class Revision:
    """A fetched or removed revision. ``content_hash`` of a removed one: its bytes are not dealt
    with yet. ``shared``: the other fetched revisions, of any item, with the same bytes."""

    id: UUID
    source_revision: str
    fetched_at: datetime
    status: str
    content_hash: str | None
    shared: int


async def source_of(conn: Conn, source: str | UUID) -> Source | None:
    """The source with this name, or with this id."""
    statement = _BY_ID if isinstance(source, UUID) else _BY_NAME
    row = await (await conn.execute(statement.encode(), (source,))).fetchone()
    return None if row is None else Source(*row)


async def item_of(conn: Conn, source_id: UUID, external_id: str) -> Item | None:
    row = await (await conn.execute(_ITEM, (source_id, external_id))).fetchone()
    return None if row is None else Item(*row)


async def revisions(conn: Conn, asset_id: UUID) -> list[Revision]:
    """The fetched and the removed revisions of the item, those with bytes first, oldest first."""
    rows = await (await conn.execute(_LIST, (asset_id,))).fetchall()
    return [Revision(*row) for row in rows]


async def held_elsewhere(conn: Conn, hashes: Sequence[str], ids: Sequence[UUID]) -> int:
    """How many fetched revisions but ``ids`` hold one of these blobs."""
    bound = {"hashes": list(hashes), "ids": list(ids)}
    row = await (await conn.execute(_HELD_ELSEWHERE, bound)).fetchone()
    return 0 if row is None else int(row[0])


async def sizes(conn: Conn, hashes: Sequence[str]) -> dict[str, int]:
    """The sizes of the stored blobs; empty for a role that may not read the ledger, as the
    operator's command line role."""
    may = await (await conn.execute(_MAY_SIZE)).fetchone()
    if may is None or may[0] is not True:
        return {}
    rows = await (await conn.execute(_STORED, (list(hashes),))).fetchall()
    return {row[0]: int(row[1]) for row in rows}


async def newest_put(conn: Conn, hashes: Sequence[str]) -> datetime | None:
    row = await (await conn.execute(_NEWEST, (list(hashes),))).fetchone()
    return None if row is None else row[0]


async def empty(conn: Conn, ids: Sequence[UUID]) -> None:
    await conn.execute(_EMPTY, (REASON, list(ids)))


async def needed(conn: Conn, content_hash: str) -> bool:
    """Whether a revision that is not removed names the blob."""
    row = await (await conn.execute(_NEEDED, (content_hash,))).fetchone()
    return row is None or row[0] is True


async def running_job(conn: Conn, content_hash: str, kinds: Sequence[str]) -> str | None:
    """Of ``kinds``, the first that has a running job for a source with a revision, in any state,
    of these bytes."""
    bound = {"hash": content_hash, "kinds": list(kinds)}
    row = await (await conn.execute(_RUNNING, bound)).fetchone()
    return None if row is None else str(row[0])


async def clear_hash(conn: Conn, ids: Sequence[UUID], content_hash: str) -> None:
    await conn.execute(_CLEAR, (list(ids), content_hash))
