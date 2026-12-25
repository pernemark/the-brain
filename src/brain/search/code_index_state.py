"""What the code index jobs saw of the newest manifest of each repository: whether Zoekt serves its
archive, and whether one still waits for the indexer (``docs/work/M08-31.md`` decisions 1 and 2).

Kept for the gap report and for the pause between two archives of the same files. Nothing here
decides access.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, NamedTuple
from uuid import UUID

from brain.search.code_manifest import Conn

# With so many jobs in a row that found the archive not served, the same files are archived again
# only when the last archive was given longer ago than this.
PAUSE_FROM: Final = 2
PAUSE_HOURS: Final = 24
_NEWEST_EACH = (
    "SELECT DISTINCT ON (repo_key) repo_key, snapshot, files, unserved, waited, "
    "created_at > clock_timestamp() - make_interval(hours => %s) "
    "FROM code_index_snapshots "
    "WHERE source_id = %s ORDER BY repo_key, created_at DESC, snapshot"
)
_BEGIN = (
    "INSERT INTO code_index_snapshots "
    "(source_id, repo_key, snapshot, created_at, files, unserved, waited) "
    "VALUES (%s, %s, %s, clock_timestamp(), %s, %s, %s) "
    "ON CONFLICT (source_id, repo_key, snapshot) "
    "DO UPDATE SET unserved = excluded.unserved, waited = excluded.waited"
)
_SET = (
    "UPDATE code_index_snapshots SET unserved = %s, waited = %s "
    "WHERE source_id = %s AND repo_key = %s AND snapshot = %s"
)


class Seen(NamedTuple):
    """Of a manifest: how many jobs in a row found its archive taken and not served, and whether
    the last one found an archive of the repository that waited."""

    unserved: int
    waited: bool


@dataclass(frozen=True, slots=True)
class Newest:
    """The newest manifest of a repository, as the last job left it. ``recent``: its archive was
    given less than :data:`PAUSE_HOURS` ago, by the clock of the database."""

    snapshot: str
    files: int
    seen: Seen
    recent: bool

    def pauses(self, unserved: int) -> bool:
        """Whether the same files are not archived again yet, after so many jobs."""
        return unserved >= PAUSE_FROM and self.recent


async def newest(conn: Conn, source_id: UUID) -> dict[str, Newest]:
    """By repository of the source, its newest manifest. A short transaction of its own."""
    async with conn.transaction():
        cursor = await conn.execute(_NEWEST_EACH.encode(), (PAUSE_HOURS, source_id))
        return {
            str(key): Newest(str(snapshot), files, Seen(unserved, waited), recent)
            for key, snapshot, files, unserved, waited, recent in await cursor.fetchall()
        }


async def begin(
    conn: Conn, source_id: UUID, repo_key: str, snapshot: str, files: int, seen: Seen
) -> None:
    """In the caller's transaction, just before ``code_manifest.write`` of the same snapshot, which
    stays the last statement before its archive is put in place: what is known of it."""
    key = (source_id, repo_key, snapshot)
    await conn.execute(_BEGIN.encode(), (*key, files, seen.unserved, seen.waited))


async def record(conn: Conn, source_id: UUID, repo_key: str, snapshot: str, seen: Seen) -> None:
    """In a transaction of its own: what is known of the manifest of ``snapshot``."""
    key = (source_id, repo_key, snapshot)
    async with conn.transaction():
        await conn.execute(_SET.encode(), (seen.unserved, seen.waited, *key))
