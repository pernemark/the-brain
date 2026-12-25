"""The text of a purged file leaves the code index with the indexer's next pass, whatever its tool
can take, and no job puts anything in the place of the request (M08-31 decision 4). Real PostgreSQL,
Git mirrors, spool and indexer script; a stub tool and a Zoekt that lists its shards. Synthetic data
only.
"""

from __future__ import annotations

import os
from uuid import UUID

import pytest

from brain.operations.gap_reads import code_groups
from brain.search import code_index_job
from brain.search.code_purge import CodePurge, purge_code
from brain.search.zoekt_client import ZoektClient
from tests.search.code_support import CodeWorld, repository_name
from tests.search.spool_indexer import Indexer

pytestmark = pytest.mark.anyio

CANARY = b"REMOVED-CANARY"
KEPT, SECRET = b"kept.txt", b"secret.txt"
FILES = {KEPT: b"kept\n", SECRET: b"text " + CANARY + b"\n"}
OLD = "0" * 64


@pytest.fixture
def indexer(code: CodeWorld) -> Indexer:
    return Indexer(code)


async def job(code: CodeWorld, indexer: Indexer, source: UUID, *, force: bool = False) -> None:
    env = code.env()
    client = ZoektClient(env.settings, indexer.zoekt())
    try:
        await code_index_job.index_code(env, client, source, force=force)
    finally:
        await client.aclose()


async def purge(code: CodeWorld, indexer: Indexer, source: UUID) -> CodePurge:
    env = code.env()
    client = ZoektClient(env.settings, indexer.zoekt())
    try:
        return await purge_code(env, client, source, "github", removed=False)
    finally:
        await client.aclose()


async def purged_file(code: CodeWorld, indexer: Indexer) -> UUID:
    """Two repositories are indexed. A file of the first is deleted and what the purge of the items
    does to the manifests is done; from here on the tool can take no archive."""
    source = await code.source()
    ids = await code.repository(source, 1, FILES)
    await code.repository(source, 2, {KEPT: b"in order\n"})
    await job(code, indexer, source)
    await indexer.work()
    assert indexer.holding(CANARY)  # the control
    await code.mirror(source, 1, {SECRET: None})
    await code.delete(source, 1, SECRET)
    await code.execute("DELETE FROM code_index_files WHERE asset_id = %s", ids[SECRET])
    indexer.failing(True)
    return source


async def missing(code: CodeWorld, source: UUID) -> dict[str, int]:
    """What the gap report says of the files of the source, which have no collection."""
    async with code.connect() as conn:
        groups = await code_groups(conn, source)
    return {each.code: each.items for each in groups.get(None, [])}


def held(indexer: Indexer) -> list[str]:
    return [name.rsplit("-", 1)[1] for name, _, _ in indexer.shards()]


@pytest.mark.parametrize("force", [False, True], ids=["job", "reindex"])
@pytest.mark.parametrize("jobs", [0, 1, 3])
async def test_a_purged_text_goes_with_the_next_pass(
    code: CodeWorld, indexer: Indexer, jobs: int, force: bool
) -> None:
    """Mutations: an archive in the place of the purge's request; the job, and a reindex, replaces
    a request that waits."""
    source = await purged_file(code, indexer)
    assert await purge(code, indexer, source) == CodePurge(1, 1)
    for _ in range(jobs):
        await job(code, indexer, source, force=force)
        # A reindex archives the repository beside it, of which nothing has to go.
        waiting = [name for name in code.requests(source) if name.startswith("r1.")]
        assert waiting == ["r1.delete"]
    if not (jobs and force):
        assert code.requests(source) == ["r1.delete"]
    # Of the repository beside it, the second reindex found the archive of the first one waiting.
    report = {"no_archive": 1} | ({"waiting": 1} if jobs == 3 and force else {})
    assert await missing(code, source) == report
    await indexer.work()
    assert await missing(code, source) == report
    assert indexer.holding(CANARY) == []
    assert held(indexer) == ["r2"]
    assert await purge(code, indexer, source) == CodePurge(0, 0)
    assert code.requests(source) == []
    indexer.failing(False)
    await job(code, indexer, source)  # the first one after the pass
    snapshot = await code.newest(source, 1)
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    assert await missing(code, source) == {}
    await indexer.work()
    assert held(indexer) == ["r1", "r2"]
    assert indexer.holding(CANARY) == []


async def test_a_repository_that_changes_before_each_purge(
    code: CodeWorld, indexer: Indexer
) -> None:
    """The archive of the change waits when the purge comes, as with an indexer far behind."""
    source = await purged_file(code, indexer)
    for turn in range(3):
        await code.repository(source, 1, {b"new.txt": f"turn {turn}\n".encode()})
        await job(code, indexer, source)
        archived = turn == 0  # afterwards the request to remove waits
        assert [name.endswith(".tar") for name in code.requests(source)] == [archived]
        assert await purge(code, indexer, source) == CodePurge(1, 1)
        assert code.requests(source) == ["r1.delete"]
        assert await code.newest(source, 1) is None
    await indexer.work()
    assert indexer.holding(CANARY) == []
    assert held(indexer) == ["r2"]


@pytest.mark.parametrize("force", [False, True], ids=["job", "reindex"])
@pytest.mark.parametrize("beside", ["nothing", "the newest archive", "an older archive"])
async def test_a_removal_that_waits_is_left_alone(
    code: CodeWorld, indexer: Indexer, beside: str, force: bool
) -> None:
    """Whatever wrote it, and however the repository stands: only the request stays, without a
    manifest, and the first job after the pass archives the repository.
    Mutations: what waits beside it stays; the manifest is kept."""
    source = await code.source()
    await code.repository(source, 1, FILES)
    await job(code, indexer, source)
    snapshot = await code.newest(source, 1)
    assert snapshot is not None
    archive = code.spool / f"{repository_name(source, 1)}.{snapshot}.tar"
    request = code.spool / f"{repository_name(source, 1)}.delete"
    if beside == "nothing":
        await indexer.work()
    elif beside == "an older archive":
        archive.rename(archive.with_name(f"{repository_name(source, 1)}.{OLD}.tar"))
    # As when the indexer could not take it once: a further count would begin the pause.
    await code.execute("UPDATE code_index_snapshots SET unserved = 1")
    request.touch()
    if beside == "nothing":
        os.utime(request, (1, 1))  # to see that it is not written anew
    for _ in range(2):
        await job(code, indexer, source, force=force)
        assert code.requests(source) == ["r1.delete"]
        assert await code.newest(source, 1) is None
    if beside == "nothing":
        assert request.stat().st_mtime == 1
    await indexer.work()
    assert indexer.shards() == []
    await job(code, indexer, source, force=force)
    assert code.requests(source) == [f"r1.{snapshot}.tar"]
    assert await code.newest(source, 1) == snapshot
    assert await code.rows("SELECT unserved, waited FROM code_index_snapshots") == [(0, False)]
