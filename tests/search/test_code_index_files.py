"""The read of a repository's files: its own files only, and by the index under every plan
(M08-15 criterion 6). Real PostgreSQL; synthetic data only."""

from __future__ import annotations

import pytest

from brain.search import code_manifest as manifest
from brain.search.code_items_policy import name_of
from tests.search.code_support import CodeWorld

pytestmark = pytest.mark.anyio

PATHS = (b"a.txt", b"%x", b"-x", b"~x", b"0x", b"z/z.txt")


async def test_each_repository_gets_its_own_files(code: CodeWorld) -> None:
    source = await code.source()
    for repo in (1, 10, 11):
        for path in PATHS:
            await code.add(source, repo, path, b"%d " % repo + path)
    async with code.connect() as conn:
        for repo in (1, 10, 11):
            files = await manifest.live_files(conn, source, f"r{repo}")
            assert sorted(name_of(file.escaped) or "" for file in files) == sorted(
                path.decode() for path in PATHS
            )
            owners = await conn.execute(
                b"SELECT DISTINCT split_part(external_id, '/', 2) FROM assets WHERE id = ANY(%s)",
                ([file.asset_id for file in files],),
            )
            assert await owners.fetchall() == [(str(repo),)]


async def test_every_plan_reads_the_files_by_the_index(code: CodeWorld) -> None:
    source, other = await code.source(), await code.source()
    await code.execute(
        "INSERT INTO assets (source_id, external_id, path) "
        "SELECT s, 'repo/' || n %% 100 || '/file/f' || n, 'p' "
        "FROM unnest(%s::uuid[]) AS s, generate_series(1, 5000) AS n",
        [source, other],
    )
    await code.execute(
        "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
        "SELECT id, 'git:' || repeat('a', 40), repeat('b', 64), 'fetched' FROM assets"
    )
    await code.execute(
        "UPDATE assets a SET current_revision_id = r.id FROM asset_revisions r "
        "WHERE r.asset_id = a.id"
    )
    for table in ("assets", "asset_revisions"):
        await code.execute(f"ANALYZE {table}")
    statement = manifest._FILES.replace("%(source)s", "$1")
    statement = statement.replace("%(first)s", "$2").replace("%(after)s", "$3")
    async with code.connect() as conn, conn.transaction():
        await conn.execute("SET LOCAL plan_cache_mode = force_generic_plan")
        await conn.execute(f"PREPARE files (uuid, text, text) AS {statement}".encode())
        explain = f"EXPLAIN EXECUTE files ('{source}', 'repo/1/file/', 'repo/1/file0')"
        cursor = await conn.execute(explain.encode())
        plan = "\n".join(row[0] for row in await cursor.fetchall())
    assert "assets_source_live_external_idx" in plan
    assert "Seq Scan on assets" not in plan
    (condition,) = [
        line for line in plan.splitlines() if "Index Cond" in line and "external_id" in line
    ]
    assert ">=" in condition
    assert "<" in condition
