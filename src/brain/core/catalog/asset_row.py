"""What of the stored title and link a change of an asset's row lets go
(``docs/work/M12-118.md`` decision 8). ``catalog.assets`` otherwise keeps those that a change does
not name. It decides nothing about who may see content."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg


async def drop_old_name(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    fields: tuple[str | None, str | None, str | None, UUID | None],
    revision_id: UUID | None,
) -> None:
    """Called before the write of ``fields`` (the new path, title, link and collection; None keeps
    the stored value). A write that changes the path or the current revision keeps no title or link
    it does not name, unless the item holds a text after it. The caller holds the asset row
    locked."""
    path, title, link, _ = fields
    await conn.execute(
        "UPDATE assets a SET title = CASE WHEN %(title)s THEN NULL ELSE a.title END, "
        "canonical_url = CASE WHEN %(link)s THEN NULL ELSE a.canonical_url END "
        "WHERE a.id = %(asset)s "
        "AND (a.path <> coalesce(%(path)s, a.path) OR a.current_revision_id "
        "IS DISTINCT FROM coalesce(%(revision)s::uuid, a.current_revision_id)) "
        "AND NOT EXISTS (SELECT 1 FROM asset_revisions r "
        "WHERE r.id = coalesce(%(revision)s::uuid, a.current_revision_id) "
        "AND r.crawl_status = 'fetched')",
        {
            "title": title is None,
            "link": link is None,
            "path": path,
            "revision": revision_id,
            "asset": asset_id,
        },
    )
