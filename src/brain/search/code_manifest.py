"""The SQL of the code index: the live files of a repository, and the manifest that says which
asset revision each file of a snapshot is (``docs/work/M08-5.md`` decision 4).

Nothing here decides access. A file is mapped only by the whole key ``(source, repository,
snapshot, path)``. Except where a function says that it runs in the caller's transaction, each is
one short transaction of its own.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.search import code_items_policy as items
from brain.search.code_items_policy import CodeFile

Conn = psycopg.AsyncConnection[Any]

KEPT_SNAPSHOTS: Final = 2
_CURRENT = (
    "FROM assets a JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
)
_LIVE = "WHERE a.source_id = %(source)s AND a.deleted_at IS NULL "
_REPOSITORIES = (
    "SELECT DISTINCT 'r' || split_part(a.external_id, '/', 2) "
    f"{_CURRENT}{_LIVE} AND a.external_id ~ '^repo/[1-9][0-9]{{0,18}}/file/' "
    "UNION SELECT repo_key FROM code_index_snapshots WHERE source_id = %(source)s"
)
_FILES = (
    "SELECT a.external_id, r.source_revision, a.id, r.id, o.size "
    f"{_CURRENT}LEFT JOIN content_objects o ON o.content_hash = r.content_hash "
    # A range in the collation of ``assets_source_live_external_idx``, so that every plan can use
    # that index (M08-15 decision 1).
    f'{_LIVE} AND a.external_id COLLATE "C" >= %(first)s AND a.external_id COLLATE "C" < %(after)s'
)
_NEWEST = (
    "SELECT snapshot FROM code_index_snapshots WHERE source_id = %s AND repo_key = %s "
    "ORDER BY created_at DESC, snapshot LIMIT 1"
)
_NEWEST_EACH = (
    "SELECT DISTINCT ON (repo_key) repo_key, snapshot, files FROM code_index_snapshots "
    "WHERE source_id = %s ORDER BY repo_key, created_at DESC, snapshot"
)
_ROWS = (
    "SELECT path, asset_id, revision_id FROM code_index_files "
    "WHERE source_id = %s AND repo_key = %s AND snapshot = %s"
)
_UPSERT = (
    "INSERT INTO code_index_snapshots (source_id, repo_key, snapshot, created_at, files) "
    "VALUES (%s, %s, %s, clock_timestamp(), %s) ON CONFLICT (source_id, repo_key, snapshot) "
    "DO UPDATE SET created_at = excluded.created_at"
)
_FORGET = "DELETE FROM code_index_files WHERE source_id = %s AND repo_key = %s AND snapshot = %s"
_INSERT = (
    "INSERT INTO code_index_files (source_id, repo_key, snapshot, path, asset_id, revision_id) "
    "SELECT %s, %s, %s, f.path, f.asset_id, f.revision_id "
    "FROM unnest(%s::text[], %s::uuid[], %s::uuid[]) AS f (path, asset_id, revision_id)"
)
_RETAIN = (
    "DELETE FROM code_index_snapshots WHERE source_id = %(source)s AND repo_key = %(repo)s "
    "AND snapshot NOT IN (SELECT snapshot FROM code_index_snapshots "
    "WHERE source_id = %(source)s AND repo_key = %(repo)s "
    "ORDER BY created_at DESC, snapshot LIMIT %(kept)s)"
)
# By snapshot of the sources, the first of its files by path. The path is read from the primary key,
# one row for each snapshot. Of one with few files none is read.
_FIRST = (
    "SELECT s.source_id, s.repo_key, s.snapshot, s.files, first.asset_id "
    "FROM code_index_snapshots s LEFT JOIN LATERAL (SELECT f.asset_id FROM code_index_files f "
    "WHERE s.files > %s AND f.source_id = s.source_id AND f.repo_key = s.repo_key "
    "AND f.snapshot = s.snapshot ORDER BY f.path LIMIT 1) AS first ON true "
    'WHERE s.source_id = ANY(%s::uuid[]) ORDER BY s.source_id, s.repo_key COLLATE "C"'
)
# By its place among the snapshots named, from 1, each with its files, both looked up by key: a join
# of the tables would read every snapshot for each piece, and sort the files. One that lost every
# row does not come.
_ARCHIVED = (
    "SELECT k.place, s.files, f.paths, f.assets "
    "FROM unnest(%s::uuid[], %s::text[], %s::char(64)[]) "
    "WITH ORDINALITY AS k (source_id, repo_key, snapshot, place) "
    "CROSS JOIN LATERAL (SELECT files FROM code_index_snapshots WHERE source_id = k.source_id "
    "AND repo_key = k.repo_key AND snapshot = k.snapshot LIMIT 1) AS s "
    "CROSS JOIN LATERAL (SELECT array_agg(path) AS paths, array_agg(asset_id) AS assets "
    "FROM code_index_files WHERE source_id = k.source_id AND repo_key = k.repo_key "
    "AND snapshot = k.snapshot HAVING count(*) > 0) AS f"
)
_NAMED = (
    "SELECT k.source_id, k.repo_key, k.snapshot, k.path, f.asset_id, f.revision_id, "
    "a.current_revision_id "
    "FROM unnest(%s::uuid[], %s::text[], %s::char(64)[], %s::text[]) "
    "AS k (source_id, repo_key, snapshot, path) "
    "JOIN code_index_files f ON f.source_id = k.source_id AND f.repo_key = k.repo_key "
    "AND f.snapshot = k.snapshot AND f.path = k.path "
    "JOIN assets a ON a.id = f.asset_id"
)
# Paths that one read asks for (M08-16 decision 6).
MAX_PATHS: Final = 500
# Snapshots whose files one statement reads (M08-24 decision 1).
MAX_SNAPSHOTS: Final = 100


@dataclass(frozen=True, slots=True, repr=False)
class SnapshotKey:
    """One snapshot of one repository."""

    source_id: UUID
    repo_key: str
    snapshot: str

    def __repr__(self) -> str:
        return "<SnapshotKey>"


@dataclass(frozen=True, slots=True)
class Row:
    """One archived file: its asset, the revision archived, and the asset's current revision."""

    asset_id: UUID
    archived: UUID
    current: UUID | None


async def repositories(conn: Conn, source_id: UUID) -> set[str]:
    """The repositories of the source with a live file or a manifest."""
    async with conn.transaction():
        cursor = await conn.execute(_REPOSITORIES.encode(), {"source": source_id})
        return {str(row[0]) for row in await cursor.fetchall()}


async def newest(conn: Conn, source_id: UUID) -> dict[str, tuple[str, int]]:
    """By repository of the source, its newest manifest: the snapshot and the number of files."""
    async with conn.transaction():
        cursor = await conn.execute(_NEWEST_EACH.encode(), (source_id,))
        return {str(row[0]): (str(row[1]), int(row[2])) for row in await cursor.fetchall()}


async def live_files(conn: Conn, source_id: UUID, repo_key: str) -> list[CodeFile]:
    """The files of the repository that can be indexed, in path order: live assets whose current
    revision is fetched and names a blob, with a path an archive may hold."""
    repository = f"repo/{repo_key.removeprefix('r')}/file"
    # "0" is the character after "/".
    bounds = {"source": source_id, "first": f"{repository}/", "after": f"{repository}0"}
    async with conn.transaction():
        cursor = await conn.execute(_FILES.encode(), bounds)
        rows = await cursor.fetchall()
    found: list[CodeFile] = []
    for external_id, revision, asset_id, revision_id, size in rows:
        code = items.code_id(items.CONNECTOR_TYPE, external_id, revision)
        name = None if code is None else items.archive_name(code.path)
        if code is None or name is None:
            continue
        ids = UUID(str(asset_id)), UUID(str(revision_id))
        found.append(CodeFile(code.escaped, name, code.blob_sha, *ids, size))
    return items.in_order(found)


async def newest_rows(
    conn: Conn, source_id: UUID, repo_key: str
) -> tuple[str, set[tuple[str, UUID, UUID]]] | None:
    """The snapshot of the newest manifest of the repository and its rows (``CodeFile.row``), or
    ``None`` when it has none."""
    async with conn.transaction():
        newest = await (await conn.execute(_NEWEST.encode(), (source_id, repo_key))).fetchone()
        if newest is None:
            return None
        cursor = await conn.execute(_ROWS.encode(), (source_id, repo_key, newest[0]))
        rows = {(row[0], UUID(str(row[1])), UUID(str(row[2]))) for row in await cursor.fetchall()}
    return str(newest[0]), rows


async def is_newest(
    conn: Conn, source_id: UUID, repo_key: str, snapshot: str, files: Sequence[CodeFile]
) -> bool:
    """Whether the newest manifest of the repository is ``snapshot`` and holds ``files``."""
    found = await newest_rows(conn, source_id, repo_key)
    return found == (snapshot, {file.row for file in files})


async def hold_source(conn: Conn, source_id: UUID) -> bool:
    """In the caller's transaction: hold the row of the enabled source until the transaction ends.
    False when it is gone or disabled. The purge (M12-6) does not wait for this row but for the
    source's code lock."""
    cursor = await conn.execute(
        "SELECT 1 FROM sources WHERE id = %s AND enabled FOR KEY SHARE", (source_id,)
    )
    return await cursor.fetchone() is not None


async def write(
    conn: Conn, source_id: UUID, repo_key: str, snapshot: str, files: Sequence[CodeFile]
) -> None:
    """In the caller's transaction: make ``snapshot``, with ``files``, the newest manifest of the
    repository, and delete all but the two newest."""
    key = (source_id, repo_key, snapshot)
    await conn.execute(_UPSERT.encode(), (*key, len(files)))
    await conn.execute(_FORGET.encode(), key)
    columns = (
        [file.escaped for file in files],
        [file.asset_id for file in files],
        [file.revision_id for file in files],
    )
    await conn.execute(_INSERT.encode(), (*key, *columns))
    kept = {"source": source_id, "repo": repo_key, "kept": KEPT_SNAPSHOTS}
    await conn.execute(_RETAIN.encode(), kept)


async def forget(conn: Conn, source_id: UUID, repo_key: str) -> None:
    """In the caller's transaction: delete every manifest of the repository."""
    await conn.execute(
        "DELETE FROM code_index_snapshots WHERE source_id = %s AND repo_key = %s",
        (source_id, repo_key),
    )


def _columns(keys: Sequence[SnapshotKey]) -> tuple[list[UUID], list[str], list[str]]:
    return (
        [key.source_id for key in keys],
        [key.repo_key for key in keys],
        [key.snapshot for key in keys],
    )


async def first_files(
    conn: Conn, sources: Collection[str], small: int
) -> dict[SnapshotKey, UUID | None]:
    """The snapshots kept of the repositories of ``sources``, the two of one repository one after
    the other, each with the asset of its first file by path, or ``None`` when it has at most
    ``small`` files. A larger one that lost every row is left out. One statement, always sent."""
    asked = (small, list(sources))
    cursor = await conn.execute(_FIRST.encode(), asked, prepare=False, binary=True)
    return {
        SnapshotKey(source_id, repo_key, snapshot): first
        for source_id, repo_key, snapshot, files, first in await cursor.fetchall()
        if files <= small or first is not None
    }


async def complete(conn: Conn, keys: Sequence[SnapshotKey]) -> dict[SnapshotKey, list[UUID]]:
    """Of the snapshots ``keys``, those whose manifest still names every file archived, each with
    the assets of its files. One that lost a row or has a path without an archive name is left out:
    its shard may hold a file that nothing names.

    At most :data:`MAX_SNAPSHOTS` a statement, so that not all paths are held at once. **The first
    statement is always sent,** also without keys: whether a table can be read must not depend on
    what the sources hold (M08-26 decision 4). Reads on the given connection only."""
    found: dict[SnapshotKey, list[UUID]] = {}
    # The two snapshots of a repository come one after the other and share most files: a path that
    # had a name in the one before is not checked again, and the id of an asset is held once.
    checked: set[str] = set()
    ids: dict[UUID, UUID] = {}
    for first in range(0, max(len(keys), 1), MAX_SNAPSHOTS):
        piece = keys[first : first + MAX_SNAPSHOTS]
        cursor = await conn.execute(_ARCHIVED.encode(), _columns(piece), prepare=False, binary=True)
        async for place, files, paths, assets in cursor:
            named = set(paths)
            if len(paths) != files or any(items.name_of(path) is None for path in named - checked):
                continue
            checked, ids = named, {one: ids.get(one, one) for one in assets}
            found[piece[place - 1]] = list(ids.values())
    return found


def _escaped(name: str) -> str | None:
    """``E`` of the path whose archive name is ``name``, or ``None`` when no path has it. A name
    that is not Unicode text (JSON can hold a lone surrogate) is one: the error, which holds the
    name, ends here."""
    try:
        path = name.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return items.escape(path)


async def rows(
    conn: Conn, named: Iterable[tuple[SnapshotKey, str]]
) -> dict[tuple[SnapshotKey, str], Row]:
    """The files with these archive names in these snapshots, at most :data:`MAX_PATHS` a read. A
    name without a row is left out. Reads on the given connection only."""
    asked = {(key, path): name for key, name in named if (path := _escaped(name)) is not None}
    wanted = list(asked)
    found: dict[tuple[SnapshotKey, str], Row] = {}
    for first in range(0, len(wanted), MAX_PATHS):
        piece = wanted[first : first + MAX_PATHS]
        columns = (*_columns([key for key, _ in piece]), [path for _, path in piece])
        cursor = await conn.execute(_NAMED.encode(), columns, prepare=False)
        async for source_id, repo_key, snapshot, path, asset_id, archived, current in cursor:
            key = SnapshotKey(source_id, repo_key, snapshot)
            found[key, asked[key, path]] = Row(asset_id, archived, current)
    return found
