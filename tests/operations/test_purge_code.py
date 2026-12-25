"""The code index step of the purge (M12-6 criterion 16, and 3 for the shards): real PostgreSQL,
Git mirrors and Zoekt with the indexer script. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.search import code_index_job
from brain.search.code_archive import write_archive
from brain.search.code_spool import Draft
from brain.testing import services
from tests.operations.purge_support import columns_holding, expire, run_over
from tests.search.code_support import CodeWorld, real_world

pytestmark = pytest.mark.anyio

CANARY = "PURGE-CANARY"
KEPT, GONE = b"kept.txt", f"{CANARY}.txt".encode()
FILES = {KEPT: b"kept needle\n", GONE: f"body {CANARY}\n".encode()}
INDEX_DIR = "BRAIN_TEST_ZOEKT_INDEX_DIR"


@pytest.fixture
async def code(db_url: str) -> AsyncIterator[CodeWorld]:
    """On the spool of the real indexer."""
    with tempfile.TemporaryDirectory(prefix="code-") as name:
        async with real_world(db_url, Path(name)) as found:
            yield found


@pytest.fixture
def quiet(db_url: str, tmp_path: Path) -> CodeWorld:
    """On a spool that no indexer reads."""
    return CodeWorld(db_url, tmp_path)


async def disable(code: CodeWorld, source: UUID) -> None:
    await code.execute("UPDATE sources SET enabled = false WHERE id = %s", source)


async def remove(code: CodeWorld, source: UUID) -> None:
    await code.execute(
        "UPDATE sources SET enabled = false, removed_at = now() WHERE id = %s", source
    )


async def manifests(code: CodeWorld, source: UUID) -> int:
    rows = await code.rows("SELECT 1 FROM code_index_snapshots WHERE source_id = %s", source)
    return len(rows)


def shards(source: UUID) -> list[bytes]:
    directory = Path(services.require(INDEX_DIR))
    return [path.read_bytes() for path in directory.glob(f"brain-{source}-*")]


async def purged(code: CodeWorld) -> dict[str, int]:
    """One run in which every step was done; its counts."""
    report = await run_over(code.env())
    assert report.problems == []
    return report.totals


async def test_an_enabled_source_is_asked_to_remove_first(code: CodeWorld) -> None:
    """Also over an archive that the indexer has at work or that its tool cannot take: the text goes
    with the next pass, and the first job after it archives what is live (M08-31 decision 4)."""
    source = await code.source()
    await code.repository(source, 1, FILES)
    await code.index(source)
    assert any(CANARY.encode() in shard for shard in shards(source))  # the control
    await code.delete(source, 1, GONE)
    await expire(code.connect.url)
    with code.held_back():
        totals = await purged(code)
        assert code.requests(source) == ["r1.delete"]
    assert (totals["deleted"], totals["repositories"], totals["waiting"]) == (1, 1, 1)
    assert await manifests(code, source) == 0
    await code.until(source, {})
    assert shards(source) == []
    assert await columns_holding(code.connect.url, CANARY) == {
        ("assets", "external_id"),
        ("assets", "path"),
    }
    with code.held_back():
        totals = await purged(code)
        assert code.requests(source) == []
    assert (totals["repositories"], totals["waiting"]) == (0, 0)
    await code.index(source)
    assert set(await code.served(source)) == {"r1"}
    assert shards(source)
    assert not any(CANARY.encode() in shard for shard in shards(source))


async def test_a_disabled_source_loses_its_stale_repositories_alone(code: CodeWorld) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await code.repository(source, 2, {KEPT: b"untouched\n"})
    await code.index(source)
    other = await code.newest(source, 2)
    assert other is not None
    await code.delete(source, 1, GONE)
    await disable(code, source)
    await expire(code.connect.url)
    totals = await purged(code)
    assert (totals["repositories"], totals["waiting"]) == (1, 1)
    await code.until(source, {"r2": other})
    assert await code.newest(source, 1) is None
    totals = await purged(code)
    assert (totals["repositories"], totals["waiting"]) == (0, 0)
    assert not any(CANARY.encode() in shard for shard in shards(source))
    await code.execute("UPDATE sources SET enabled = true WHERE id = %s", source)
    await code.index(source)  # what is live comes back with the next job
    assert set(await code.served(source)) == {"r1", "r2"}


async def test_a_removed_source_loses_everything(code: CodeWorld) -> None:
    source, second = await code.source(), await code.source()
    for repo in (1, 2):
        await code.repository(source, repo, FILES)
    await code.repository(second, 1, {KEPT: b"untouched\n"})
    await code.index(source)
    await code.index(second)
    held = shards(second)
    await remove(code, source)
    await expire(code.connect.url)
    totals = await purged(code)
    assert (totals["removed"], totals["repositories"], totals["waiting"]) == (4, 2, 2)
    assert await manifests(code, source) == 0
    await code.until(source, {})
    assert shards(source) == []
    with code.held_back():
        totals = await purged(code)
        assert code.requests(source) == []
    assert (totals["repositories"], totals["waiting"]) == (0, 0)
    assert shards(second) == held
    assert await manifests(code, second) == 1


async def test_a_file_that_left_the_index_before_writes_no_request(code: CodeWorld) -> None:
    source = await code.source()
    await code.repository(source, 1, FILES)
    await code.index(source)
    await code.delete(source, 1, GONE)
    await code.index(source)
    await disable(code, source)
    await expire(code.connect.url)
    before = await code.newest(source, 1)
    with code.held_back():
        totals = await purged(code)
        assert code.requests(source) == []
    assert (totals["deleted"], totals["repositories"]) == (1, 0)
    assert await code.newest(source, 1) == before


async def test_a_pending_archive_is_stale_too(quiet: CodeWorld) -> None:
    source = await quiet.source()
    await quiet.repository(source, 1, FILES)
    await quiet.run(source)
    assert [name.endswith(".tar") for name in quiet.requests(source)] == [True]
    await quiet.delete(source, 1, GONE)
    await disable(quiet, source)
    await expire(quiet.connect.url)
    totals = await purged(quiet)
    assert (totals["repositories"], totals["waiting"]) == (1, 0)
    assert quiet.requests(source) == ["r1.delete"]
    assert await manifests(quiet, source) == 0


@pytest.mark.parametrize("enabled", [False, True], ids=["disabled", "enabled"])
async def test_a_whole_pending_archive_is_not_stale(quiet: CodeWorld, enabled: bool) -> None:
    source = await quiet.source()
    await quiet.repository(source, 1, FILES)
    await quiet.repository(source, 2, {KEPT: b"untouched\n"})
    await quiet.run(source)
    pending = {path.name: path.read_bytes() for path in quiet.spool.glob(f"brain-{source}-r2.*")}
    assert [name.endswith(".tar") for name in pending] == [True]  # no indexer took it
    whole = await quiet.newest(source, 2)
    assert whole is not None
    await quiet.delete(source, 1, GONE)
    if not enabled:
        await disable(quiet, source)
    await expire(quiet.connect.url)
    totals = await purged(quiet)
    assert totals["repositories"] == 1  # the one that lost a file
    for name, held in pending.items():
        assert (quiet.spool / name).read_bytes() == held
    assert await quiet.newest(source, 2) == whole


async def test_another_connector_type_has_no_code_step(quiet: CodeWorld) -> None:
    source = await quiet.source("fake")
    name = quiet.spool / f"brain-{source}-r1.delete"
    name.touch()
    await remove(quiet, source)
    await expire(quiet.connect.url)
    assert (await purged(quiet))["repositories"] == 0
    assert name.exists()


@pytest.mark.parametrize("paused", ["archive", "publish"])
async def test_a_code_job_that_started_before_the_purge(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, paused: str
) -> None:
    """The job read the file while it was live and spools it after the catalog part. The purge
    waits for the job's lock and then sees what it left: at the latest the next run is clean."""
    source = await code.source()
    await code.repository(source, 1, FILES)
    reached, go = asyncio.Event(), asyncio.Event()

    async def wait() -> None:
        if not reached.is_set():
            reached.set()
            await go.wait()

    async def archive(*given: Any) -> Any:
        held = await write_archive(*given)
        await wait()
        return held

    real_sync = Draft.sync

    async def sync(self: Draft) -> None:
        await real_sync(self)
        await wait()

    if paused == "archive":
        monkeypatch.setattr(code_index_job, "write_archive", archive)
    else:
        monkeypatch.setattr(Draft, "sync", sync)
    job = asyncio.create_task(code.run(source))
    await asyncio.wait_for(reached.wait(), 30)
    await code.delete(source, 1, GONE)
    await disable(code, source)
    await expire(code.connect.url)
    run = asyncio.create_task(run_over(code.env()))
    while not await code.rows("SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"):
        assert not run.done()
        await asyncio.sleep(0.02)
    go.set()
    await asyncio.wait([job, run])
    assert run.result().problems == []
    job.exception()  # a job whose revision went may fail; it is retried
    await purged(code)
    await code.until(source, {})
    assert await manifests(code, source) == 0
    assert not any(CANARY.encode() in shard for shard in shards(source))


async def test_drafts_of_a_crashed_job_go(quiet: CodeWorld) -> None:
    source = await quiet.source()
    await quiet.repository(source, 1, FILES)
    left = quiet.spool / f".brain-{source}-r1.{'0' * 16}.tmp"
    left.write_bytes(CANARY.encode())
    await purged(quiet)
    assert not os.path.lexists(left)
