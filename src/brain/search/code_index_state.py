"""What the code index jobs know of the newest manifest of each repository. Nothing here decides
access."""

from __future__ import annotations

from uuid import UUID

from brain.search.code_manifest import Conn

_NEWEST_EACH = (
    "SELECT DISTINCT ON (repo_key) repo_key, snapshot, files FROM code_index_snapshots "
    "WHERE source_id = %s ORDER BY repo_key, created_at DESC, snapshot"
)


async def newest(conn: Conn, source_id: UUID) -> dict[str, tuple[str, int]]:
    """By repository of the source, its newest manifest: the snapshot and the number of files."""
    async with conn.transaction():
        cursor = await conn.execute(_NEWEST_EACH.encode(), (source_id,))
        return {str(row[0]): (str(row[1]), int(row[2])) for row in await cursor.fetchall()}
