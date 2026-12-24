"""The catalog's part of the purge: what is due, and what becomes of it (``docs/work/M12-6.md``
decisions 3 to 5 and 8; spec D13).

Three classes are due, and the first that applies counts: every item of a source removed at or
before the cutoff, every item of a collection retired at or before it, and every item deleted at or
before it. A live item in a live collection of a source that is not removed is never due, whatever
its evidence says: that is a permission fact, and only ``brain.permissions`` reads it.

An item of a removed source loses its row. Any other becomes a **tombstone**, in the shape the
engine writes for an item it only ever saw deleted: ``path`` is the external id, there is no title,
URL, revision, evidence or coverage row, and the change log is one new row. Its collection never
changes: that is what holds a retired item out of a live collection (M12-13). Nothing here can make
an item visible: a tombstone is deleted, which every decision refuses, and it has no evidence.

A tombstone is done. If a later ``ignored`` change stored evidence on it, only the evidence goes.

The caller gives the cutoff, from the database's clock at the start of its run, and one transaction
per batch, at READ COMMITTED. In it, it calls :func:`hold`, locks the relationships, asks
:func:`still_due`, which reads again what the locks now keep still, and only then purges.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

import psycopg

from brain.core import coverage
from brain.core.catalog import checkpoints, evidence

Conn = psycopg.AsyncConnection[Any]
Class = Literal["removed", "retired", "deleted"]
CLASSES: tuple[Class, ...] = ("removed", "retired", "deleted")

LOCK_TIMEOUT = "30s"

# The engine gives the change row of a deletion or a rename the paths of the item, so a log with a
# path is one of an item that had content. ``ignored`` rows have none.
_BARE = (
    "(a.deleted_at IS NOT NULL AND a.path = a.external_id AND a.title IS NULL "
    "AND a.canonical_url IS NULL AND a.current_revision_id IS NULL "
    "AND NOT EXISTS (SELECT 1 FROM asset_revisions r WHERE r.asset_id = a.id) "
    "AND NOT EXISTS (SELECT 1 FROM asset_changes c WHERE c.asset_id = a.id "
    "AND coalesce(c.old_path, c.new_path) IS NOT NULL))"
)
_CLASS = (
    "CASE WHEN s.removed_at <= %(cutoff)s THEN 'removed' "
    "WHEN k.retired_at <= %(cutoff)s THEN 'retired' ELSE 'deleted' END"
)
_DUE = (
    "FROM assets a JOIN sources s ON s.id = a.source_id "
    "LEFT JOIN collections k ON k.id = a.collection_id AND k.source_id = a.source_id "
    "WHERE (s.removed_at <= %(cutoff)s "
    "OR ((k.retired_at <= %(cutoff)s OR a.deleted_at <= %(cutoff)s) "
    f"AND (NOT {_BARE} OR {evidence.HAS_EVIDENCE})))"
)
_COUNT = f"SELECT {_CLASS}, count(*) {_DUE} GROUP BY 1"
_PAGE = (
    f"SELECT a.id {_DUE} AND a.source_id = %(source)s "
    "AND (%(after)s::uuid IS NULL OR a.id > %(after)s::uuid) ORDER BY a.id LIMIT %(limit)s"
)
_STILL = f"SELECT a.id, {_CLASS}, {_BARE} {_DUE} AND a.id = ANY(%(ids)s) ORDER BY a.id"
_SOURCES = (
    "SELECT id, connector_type, enabled, coalesce(removed_at <= %s, false) FROM sources ORDER BY id"
)
# The repository's own item is a tombstone that is due by its own time or its collection's, and
# nothing below it is live.
_GONE = (
    "SELECT EXISTS (SELECT 1 FROM assets a "
    "LEFT JOIN collections k ON k.id = a.collection_id AND k.source_id = a.source_id "
    "WHERE a.source_id = %(source)s AND a.external_id = %(item)s "
    "AND (a.deleted_at <= %(cutoff)s OR k.retired_at <= %(cutoff)s) "
    f"AND {_BARE} AND NOT {evidence.HAS_EVIDENCE}) "
    "AND NOT EXISTS (SELECT 1 FROM assets b WHERE b.source_id = %(source)s "
    "AND b.deleted_at IS NULL AND starts_with(b.external_id, %(item)s || '/'))"
)


@dataclass(frozen=True, slots=True)
class PurgeSource:
    """``removed``: due as a removed source."""

    id: UUID
    connector_type: str
    enabled: bool
    removed: bool


@dataclass(frozen=True, slots=True)
class Due:
    """An item found due under the locks. ``bare``: a tombstone already, with evidence only."""

    id: UUID
    kind: Class
    bare: bool


async def list_sources(conn: Conn, cutoff: datetime) -> list[PurgeSource]:
    async with conn.transaction():
        rows = await (await conn.execute(_SOURCES, (cutoff,))).fetchall()
    return [PurgeSource(*row) for row in rows]


async def count_due(conn: Conn, cutoff: datetime) -> dict[Class, int]:
    """How many items of each class are due."""
    async with conn.transaction():
        rows = await (await conn.execute(_COUNT.encode(), {"cutoff": cutoff})).fetchall()
    found = {row[0]: int(row[1]) for row in rows}
    return {kind: found.get(kind, 0) for kind in CLASSES}


async def due_page(
    conn: Conn, source_id: UUID, cutoff: datetime, after: UUID | None, limit: int
) -> list[UUID]:
    """The due items of the source after ``after``, in id order. Read without a lock."""
    bound = {"cutoff": cutoff, "source": source_id, "after": after, "limit": limit}
    async with conn.transaction():
        return [row[0] for row in await (await conn.execute(_PAGE.encode(), bound)).fetchall()]


async def _bound_waits(conn: Conn) -> None:
    await conn.execute("SELECT set_config('lock_timeout', %s, true)", (LOCK_TIMEOUT,))


async def hold(conn: Conn, source: PurgeSource, ids: Sequence[UUID], now: datetime) -> None:
    """In the caller's transaction: lock the source's checkpoint row, the collections of these
    items and the items, each in id order. A wait over ``LOCK_TIMEOUT``, for these and for every
    later lock of the transaction, is ``psycopg.errors.LockNotAvailable``.

    The items of a removed source lose their rows, so they are locked against foreign keys too."""
    await _bound_waits(conn)
    await checkpoints.lock(conn, source.id, now)
    bound = (list(ids),)
    await conn.execute(
        "SELECT id FROM collections WHERE id IN (SELECT collection_id FROM assets "
        "WHERE id = ANY(%s)) ORDER BY id FOR NO KEY UPDATE",
        bound,
    )
    rows = "SELECT id FROM assets WHERE id = ANY(%s) ORDER BY id"
    strength = " FOR UPDATE" if source.removed else " FOR NO KEY UPDATE"
    await conn.execute((rows + strength).encode(), bound)


async def still_due(conn: Conn, ids: Sequence[UUID], cutoff: datetime) -> list[Due]:
    """Those of the locked items that are due now: a reinstate or a restore that committed before
    the lock was granted takes its items out."""
    bound = {"cutoff": cutoff, "ids": list(ids)}
    return [Due(*row) for row in await (await conn.execute(_STILL.encode(), bound)).fetchall()]


async def purge_items(conn: Conn, due: Sequence[Due]) -> None:
    """Under the locks of :func:`hold`: make tombstones of these items, or remove the rows of a
    removed source's. Nothing else may refer to their revisions: the ledger of the document index
    refuses the removal of one that it names."""
    full = [item.id for item in due if not item.bare or item.kind == "removed"]
    await conn.execute(
        "UPDATE assets SET deleted_at = coalesce(deleted_at, now()), path = external_id, "
        "title = NULL, canonical_url = NULL, current_revision_id = NULL WHERE id = ANY(%s)",
        (full,),
    )
    await conn.execute("DELETE FROM asset_revisions WHERE asset_id = ANY(%s)", (full,))
    await evidence.forget(conn, [item.id for item in due])
    await coverage.forget(conn, full)
    await conn.execute("DELETE FROM asset_changes WHERE asset_id = ANY(%s)", (full,))
    gone = [item.id for item in due if item.kind == "removed"]
    await conn.execute("DELETE FROM assets WHERE id = ANY(%s)", (gone,))
    kept = [item.id for item in due if not item.bare and item.kind != "removed"]
    await conn.execute(
        "INSERT INTO asset_changes (asset_id, kind, change_key) "
        "SELECT * FROM unnest(%s::uuid[], %s::text[], %s::text[])",
        (kept, ["deleted"] * len(kept), [f"purge:{uuid4()}" for _ in kept]),
    )


async def purge_collections(conn: Conn, source_id: UUID, cutoff: datetime, now: datetime) -> int:
    """Remove the collections of a source that is due as removed, once it has no item left; how
    many. One transaction of its own."""
    async with conn.transaction():
        await _bound_waits(conn)
        await checkpoints.lock(conn, source_id, now)
        cursor = await conn.execute(
            "DELETE FROM collections k USING sources s WHERE s.id = k.source_id "
            "AND k.source_id = %s AND s.removed_at <= %s "
            "AND NOT EXISTS (SELECT 1 FROM assets a WHERE a.source_id = k.source_id)",
            (source_id, cutoff),
        )
        return cursor.rowcount


async def repository_gone(conn: Conn, source_id: UUID, item: str, cutoff: datetime) -> bool:
    """Whether the mirror of the repository whose own item is ``item`` may be removed: that item
    is a due tombstone and no item below it is live. A repository without an item is not gone: a
    first sync writes the mirror before the catalog."""
    bound = {"source": source_id, "item": item, "cutoff": cutoff}
    row = await (await conn.execute(_GONE.encode(), bound)).fetchone()
    return row is not None and row[0] is True


async def hold_checkpoint(conn: Conn, source_id: UUID) -> None:
    """In the caller's transaction, writing nothing: lock the source's checkpoint row if there is
    one. A sync holds it from before its mirrors to its commit."""
    await _bound_waits(conn)
    await conn.execute(
        "SELECT 1 FROM sync_checkpoints WHERE source_id = %s FOR UPDATE", (source_id,)
    )
