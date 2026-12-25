"""What a holder of an index lock still writes after its database session has ended (M12-63,
``docs/developer-commands.md``, "Locks that guard a write outside PostgreSQL"). Real PostgreSQL,
OpenSearch, Git mirrors and spool; synthetic data only.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.search import code_manifest, code_spool
from brain.search.code_purge import CodePurge, purge_code
from brain.search.search_errors import SpoolFailed
from brain.search.zoekt_client import ZoektClient
from tests.core.lost_lock_support import ADVISORY, Gate, lost_lock
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search import rebuild_support
from tests.search.code_support import CodeWorld
from tests.search.support import World, lines
from tests.search.test_code_index_unchanged import zoekt as serving_zoekt

pytestmark = pytest.mark.anyio


async def test_a_rebuild_in_its_grace_deletes_only_what_it_replaced(world: World) -> None:
    """The first rebuild waits to delete the old index, and a second replaces the first's.
    Mutation: delete every index but the run's own after the grace."""
    source = await world.source()
    await world.add(source, "a", lines("needle words"))
    await world.run(source)
    grace = Gate()
    first = rebuild_support.rebuild(world, grace=60, sleep=grace)
    async with lost_lock(world.connect.url, ADVISORY, first, grace) as task:
        second = await rebuild_support.rebuild(world)
        await world.add(source, "b", lines("needle too"))
        await world.run(source)
    assert task.result().index in second.replaced
    assert await world.indexes() == [second.index] == [await world.index()]
    assert (await rebuild_support.check(world)).state == "ok"
    assert len((await q.find(world, "needle", source)).hits) == 2


# --- the code lock, and the spool ----------------------------------------------------------------

ONE, TWO, THREE = b"one.txt", b"two.txt", b"three.txt"
TEXT = b"needle\n"


async def add(code: CodeWorld, source: UUID, *paths: bytes) -> None:
    await code.repository(source, 1, dict.fromkeys(paths, TEXT))


async def drop(code: CodeWorld, source: UUID, *paths: bytes) -> None:
    """Deleted at the source and by a sync."""
    await code.mirror(source, 1, dict.fromkeys(paths))
    for path in paths:
        await code.delete(source, 1, path)


def serving(source: UUID, *snapshots: str) -> q.Tapped:
    return c.scripted(listed={c.repository_name(source, 1): found for found in snapshots})


async def hits(code: CodeWorld, source: UUID, snapshot: str, path: bytes) -> int:
    """How many hits a search gives when Zoekt finds ``path`` in ``snapshot``."""
    match = c.file_match(c.repository_name(source, 1), snapshot, path.decode())
    found = await code.find("needle", source, transport=c.scripted(c.answer(match)))
    return len(found.hits)


def writing(monkeypatch: pytest.MonkeyPatch, gate: Gate) -> list[str]:
    """Hold the first run after its last statement before the spool, the manifest of a new
    archive; the snapshots that were written, in their order."""
    real, snapshots = code_manifest.write, []

    async def write(conn: Any, source_id: UUID, key: str, snapshot: str, files: Any) -> None:
        await real(conn, source_id, key, snapshot, files)
        snapshots.append(snapshot)
        await gate()

    monkeypatch.setattr(code_manifest, "write", write)
    return snapshots


@pytest.mark.parametrize("second", ["archives", "has nothing to do"])
async def test_the_draft_of_an_older_archive_is_deleted(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    """The next job deletes the draft of the first, whatever it does itself (an archive that was put
    in place before it is issue #641). What the first can take is the request that waits; the
    next job makes it again.
    Mutation: ``Spool.pending`` leaves the drafts."""
    source = await code.source()
    await add(code, source, ONE)
    await code.run(source, serving(source))
    waiting = code.requests(source)
    await add(code, source, TWO)
    gate = Gate()
    snapshots = writing(monkeypatch, gate)
    first_job = code.run(source, serving(source))
    async with lost_lock(code.connect.url, ADVISORY, first_job, gate) as first:
        if second == "archives":
            await add(code, source, THREE)
        else:
            await drop(code, source, TWO)
        await code.run(source, serving(source))
        newest = await code.newest(source, 1)
        assert newest is not None
        assert code.requests(source) == [f"r1.{newest}.tar"]
        assert (code.requests(source) == waiting) is (second != "archives")
    assert isinstance(first.exception(), SpoolFailed)
    older = snapshots[0]
    assert older != newest == await code.newest(source, 1)
    assert code.requests(source) == []
    assert await hits(code, source, older, TWO) == 0  # not even if it had been indexed
    await code.run(source, serving(source))
    assert code.requests(source) == [f"r1.{newest}.tar"]
    assert await hits(code, source, newest, ONE) == 1


async def test_a_late_removal_takes_a_request_until_the_next_job(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first job found no file, and the files are back for the second.
    Mutation: ``_Repository.is_unchanged`` without the look at what waits or is served."""
    source = await code.source()
    await add(code, source, ONE)
    await code.run(source, serving(source))
    await drop(code, source, ONE)
    gate = Gate()
    monkeypatch.setattr(code_manifest, "forget", gate.after(code_manifest.forget))
    first_job = code.run(source, serving(source))
    async with lost_lock(code.connect.url, ADVISORY, first_job, gate):
        await add(code, source, ONE)
        await code.run(source, serving(source))
        newest = await code.newest(source, 1)
        assert code.requests(source) == [f"r1.{newest}.tar"]
    assert code.requests(source) == []
    assert await code.newest(source, 1) == newest
    await code.run(source, serving(source))
    assert code.requests(source) == [f"r1.{newest}.tar"]


async def purged(code: CodeWorld, source: UUID, *served: str) -> CodePurge:
    """The code step of one purge."""
    env = code.env()
    client = ZoektClient(env.settings, serving(source, *served))
    try:
        return await purge_code(env, client, source, "github", removed=False)
    finally:
        await client.aclose()


async def test_the_draft_with_purged_files_is_deleted(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The files that the first job has archived are purged before it can put the archive in place.
    What it can take is the purge's request to delete; the next purge makes it again.
    Mutation: ``Spool.pending`` leaves the drafts."""
    source = await code.source()
    await add(code, source, ONE)
    await code.run(source, serving(source))
    served = await code.newest(source, 1)
    assert served is not None
    assert await hits(code, source, served, ONE) == 1
    (code.spool / f"{c.repository_name(source, 1)}.{served}.tar").unlink()  # the indexer took it
    await add(code, source, TWO)
    gate = Gate()
    snapshots = writing(monkeypatch, gate)
    first_job = code.run(source, serving(source, served))
    async with lost_lock(code.connect.url, ADVISORY, first_job, gate) as first:
        await drop(code, source, ONE, TWO)
        # What the purge of the items does to the manifests, which name them.
        await code.execute("DELETE FROM code_index_files WHERE source_id = %s", source)
        assert (await purged(code, source, served)).repositories == 1
        assert code.requests(source) == ["r1.delete"]
    assert isinstance(first.exception(), SpoolFailed)
    assert code.requests(source) == []
    assert await code.newest(source, 1) is None
    for snapshot in (served, snapshots[0]):
        assert await hits(code, source, snapshot, ONE) == 0
    assert await purged(code, source, served) == CodePurge(1, 1)
    assert code.requests(source) == ["r1.delete"]


@pytest.mark.parametrize("shard", [True, False], ids=["a shard", "no shard"])
@pytest.mark.parametrize("holder", ["job", "purge"])
@pytest.mark.parametrize("renamed", ["before", "after"])
async def test_an_archive_put_in_place_while_the_next_holder_looks(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, renamed: str, holder: str, shard: bool
) -> None:
    """The first job renames its draft just before the next holder deletes the drafts, and the
    archive is replaced in the same run, or just after, and finds no draft.
    Mutation: ``Spool.pending`` lists the requests before it deletes the drafts."""
    source = await code.source()
    served: list[str] = []
    await add(code, source, ONE)
    if shard:
        await code.run(source, serving(source))
        indexed = await code.newest(source, 1)
        assert indexed is not None
        served = [indexed]
        (code.spool / f"{c.repository_name(source, 1)}.{indexed}.tar").unlink()  # taken

    def whole() -> q.Tapped:
        return serving_zoekt(source, {"r1": served} if served else {}, files=1)

    await code.repository(source, 1, {TWO: b"needle LATE-CANARY\n"})
    gate = Gate()
    snapshots = writing(monkeypatch, gate)
    drafts: list[code_spool.Draft] = []

    class Kept(code_spool.Draft):
        def __init__(self, spool: Path, name: str) -> None:
            super().__init__(spool, name)
            drafts.append(self)

    monkeypatch.setattr(code_spool, "Draft", Kept)
    first_job = code.run(source, whole())
    outcome: list[str] = []
    async with lost_lock(code.connect.url, ADVISORY, first_job, gate) as first:
        await drop(code, source, TWO)
        listdir, unlink = os.listdir, os.unlink
        draft, older = drafts[0], f"{snapshots[0]}.tar"

        def rename_late() -> None:
            monkeypatch.setattr(os, "listdir", listdir)
            monkeypatch.setattr(os, "unlink", unlink)
            try:
                draft.publish(older)
                outcome.append("renamed")
            except SpoolFailed:
                outcome.append("no draft")
            monkeypatch.setattr(draft, "publish", lambda _: None)  # it is done

        def listed(path: Any) -> list[str]:
            found = listdir(path)
            if path == code.spool:
                rename_late()
            return found

        def unlinked(path: Any) -> None:
            unlink(path)
            if path == draft._path:
                rename_late()

        if renamed == "before":
            monkeypatch.setattr(os, "listdir", listed)
        else:
            monkeypatch.setattr(os, "unlink", unlinked)
        if holder == "job":
            await code.run(source, whole())
        else:
            env = code.env()
            client = ZoektClient(env.settings, whole())
            try:
                await purge_code(env, client, source, "github", removed=False)
            finally:
                await client.aclose()
        assert outcome == ["renamed" if renamed == "before" else "no draft"]
    assert isinstance(first.exception(), psycopg.OperationalError)
    newest = await code.newest(source, 1)
    # A new archive takes the late one's place, or the purge's request to delete. Without it, a job
    # archives what has no shard, and a purge has nothing to do.
    if holder == "purge":
        assert code.requests(source) == (["r1.delete"] if renamed == "before" else [])
    else:
        archived = renamed == "before" or not shard
        assert code.requests(source) == ([f"r1.{newest}.tar"] if archived else [])
    for request in code.spool.iterdir():
        assert b"LATE-CANARY" not in request.read_bytes()
