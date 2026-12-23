"""Repositories of many files for the tests of code search: the catalog rows are written at once,
and the archive is given to the real indexer without a mirror. Synthetic data only."""

from __future__ import annotations

import io
import tarfile
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from uuid import UUID

from brain.connectors.github import git_path_policy as github
from brain.search import code_manifest as manifest
from brain.search.code_items_policy import snapshot_id
from brain.search.code_spool import Spool
from tests.search import code_support as c
from tests.search.code_support import CodeWorld
from tests.search.support import ALICE, BOB, PLAIN

_ASSETS = (
    "WITH given AS (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], "
    "%s::boolean[]) AS g (external_id, path, revision, hash, mine)), "
    "a AS (INSERT INTO assets (source_id, external_id, path) "
    "SELECT %s, external_id, path FROM given RETURNING id, external_id), "
    "r AS (INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
    "SELECT a.id, g.revision, g.hash, 'fetched' FROM a JOIN given g USING (external_id) "
    "RETURNING 1), "
    "e AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
    "SELECT a.id, 'known', ARRAY[CASE WHEN g.mine THEN %s ELSE %s END], now() "
    "FROM a JOIN given g USING (external_id) RETURNING 1) "
    "SELECT id, external_id FROM a"
)
_CURRENT = (
    "UPDATE assets SET current_revision_id = r.id, current_evidence_id = e.id "
    "FROM asset_revisions r, permission_evidence e WHERE r.asset_id = assets.id "
    "AND e.asset_id = assets.id AND assets.source_id = %s AND assets.current_revision_id IS NULL"
)


@dataclass(frozen=True)
class Shard:
    """A repository as Zoekt serves it, and its assets by path."""

    source: UUID
    repo: int
    snapshot: str
    assets: dict[str, UUID]

    @property
    def name(self) -> str:
        return c.repository_name(self.source, self.repo)


async def spool_archive(code: CodeWorld, name: str, snapshot: str, files: dict[str, bytes]) -> None:
    """Give the real indexer an archive no job made."""
    with Spool(code.spool).draft(name) as draft:
        with tarfile.open(fileobj=draft.file, mode="w") as archive:
            for path, content in files.items():
                entry = tarfile.TarInfo(path)
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
        await draft.sync()
        draft.publish(f"{snapshot}.tar")


async def respool(code: CodeWorld, source: UUID, repo: int, files: Mapping[str, bytes]) -> str:
    """Write the manifest of the live files, which are ``files``, and give their archive to the
    indexer; the snapshot."""
    async with code.connect() as conn:
        held = await manifest.live_files(conn, source, f"r{repo}")
        assert {file.name for file in held} == set(files)
        snapshot = snapshot_id(held)
        await manifest.write(conn, source, f"r{repo}", snapshot, held)
    await spool_archive(code, c.repository_name(source, repo), snapshot, dict(files))
    return snapshot


async def shard(
    code: CodeWorld, source: UUID, repo: int, files: Mapping[str, bytes], shown: Collection[str]
) -> Shard:
    """A repository of ``files``, those in ``shown`` granted to alice and the others to bob only,
    with its manifest and (on the real indexer) its archive."""
    refs = {body: await code.store.put(body, PLAIN) for body in set(files.values())}
    ids = {github.file_id(repo, path.encode()): path for path in files}
    columns = (
        list(ids),
        [github.file_path("acme/widgets", path.encode()) for path in files],
        [github.revision(c.blob_sha(body)) for body in files.values()],
        [refs[body].content_hash for body in files.values()],
        [path in shown for path in files],
    )
    async with code.connect() as conn:
        cursor = await conn.execute(_ASSETS.encode(), (*columns, source, ALICE, BOB))
        assets = {ids[str(row[1])]: UUID(str(row[0])) for row in await cursor.fetchall()}
        await conn.execute(_CURRENT.encode(), (source,))
    snapshot = await respool(code, source, repo, files)
    return Shard(source, repo, snapshot, assets)


async def delete(code: CodeWorld, assets: Collection[UUID]) -> None:
    """In the catalog only: Zoekt still serves the files."""
    await code.execute("UPDATE assets SET deleted_at = now() WHERE id = ANY(%s)", list(assets))


async def change(code: CodeWorld, assets: Collection[UUID], content: bytes) -> None:
    """In the catalog only: a newer current revision than the one Zoekt serves."""
    ref = await code.store.put(content, PLAIN)
    await code.execute(
        "WITH r AS (INSERT INTO asset_revisions "
        "(asset_id, source_revision, content_hash, crawl_status) "
        "SELECT unnest(%s::uuid[]), %s, %s, 'fetched' RETURNING id, asset_id) "
        "UPDATE assets SET current_revision_id = r.id FROM r WHERE assets.id = r.asset_id",
        list(assets),
        github.revision(c.blob_sha(content)),
        ref.content_hash,
    )
