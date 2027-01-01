"""The write of an asset's row for one change (``catalog.assets``): what it keeps, and what of the
stored title and link it lets go (``docs/work/M12-118.md`` decision 8). It decides nothing about
who may see content."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg


async def write(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    kind: str,
    held_path: str,
    fields: tuple[str | None, str | None, str | None, UUID | None],
    revision_id: UUID | None,
) -> None:
    """``fields``: the new path, title, link and collection; None keeps the stored value, and an
    empty title empties it. A write that changes the path (from ``held_path``) or the current
    revision keeps no title or link it does not name, unless the item holds a text after it. A
    deletion names nothing and moves nothing. The caller holds the asset row locked."""
    path, title, link, collection = fields
    moved = await _leaves(conn, asset_id, held_path, path, revision_id)
    await conn.execute(
        "UPDATE assets SET path = coalesce(%s, path), "
        "title = nullif(coalesce(%s, CASE WHEN %s THEN NULL ELSE title END), ''), "
        "canonical_url = coalesce(%s, CASE WHEN %s THEN NULL ELSE canonical_url END), "
        "collection_id = coalesce(%s, collection_id), "
        "current_revision_id = coalesce(%s, current_revision_id), "
        "deleted_at = CASE WHEN %s THEN now() WHEN %s THEN NULL ELSE deleted_at END "
        "WHERE id = %s",
        (
            path,
            title,
            moved,
            link,
            moved,
            collection,
            revision_id,
            kind == "deleted",
            kind == "restored",
            asset_id,
        ),
    )


async def _leaves(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    held_path: str,
    path: str | None,
    revision_id: UUID | None,
) -> bool:
    cursor = await conn.execute(
        "SELECT r.crawl_status IS NOT DISTINCT FROM 'fetched', "
        "a.current_revision_id IS DISTINCT FROM r.id "
        "FROM assets a LEFT JOIN asset_revisions r "
        "ON r.id = coalesce(%s::uuid, a.current_revision_id) WHERE a.id = %s",
        (revision_id, asset_id),
    )
    row = await cursor.fetchone()
    assert row is not None  # the asset is locked
    return not row[0] and (path not in (None, held_path) or bool(row[1]))
