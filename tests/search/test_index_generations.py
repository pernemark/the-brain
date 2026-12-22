"""The index job: generations, a lost index and the index lock (M08-9 criteria 2 and 8)."""

from __future__ import annotations

import asyncio
import logging

import pytest

from brain.core import jobs, worker
from brain.search import index_job, index_locks
from brain.search import index_mapping_policy as mapping
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexRejected
from brain.testing.fake_embedder import FakeEmbedder
from tests.search.support import Recording, World, job, lines


@pytest.mark.anyio
async def test_a_lost_index_is_filled_again(world: World, caplog: pytest.LogCaptureFixture) -> None:
    sources = [await world.source(), await world.source()]
    assets = [await world.add(source, "a.md", lines("some words")) for source in sources]
    for source in sources:
        await world.run(source, FakeEmbedder(8))
    first_name, first = await world.index(), await world.documents()

    await world.call("DELETE", f"/{first_name}")
    caplog.set_level(logging.INFO)
    caplog.clear()
    await world.run(sources[0], FakeEmbedder(8))
    second = await world.index()
    assert second != first_name
    made = [r for r in caplog.records if r.getMessage() == "search_index_created"]
    assert [(r.levelname, r.__dict__["fields"]) for r in made] == [("WARNING", {"index": second})]
    assert {d["asset_id"] for d in (await world.documents()).values()} == {str(assets[0])}
    await world.run(sources[1], FakeEmbedder(8))
    assert await world.documents() == first
    assert {entry["index_name"] for entry in (await world.entries()).values()} == {second}


@pytest.mark.anyio
async def test_a_generation_name_that_exists_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    await world.add(source, "a")
    name = mapping.index_name(world.alias, None) + "-g20000101000000000000"
    await world.call("PUT", f"/{name}", mapping.index_body(None, 0))
    monkeypatch.setattr(index_job, "new_generation", lambda env, space: name)
    with pytest.raises(IndexRejected):
        await world.run(source)
    assert (await world.call("GET", f"/_alias/{world.alias}")).status_code == 404
    assert await world.indexes() == [name]


@pytest.mark.anyio
async def test_a_refused_alias_leaves_no_index_behind(world: World) -> None:
    await world.call("PUT", f"/{world.alias}", mapping.index_body(None, 0))
    source = await world.source()
    await world.add(source, "a")
    for _ in range(3):
        with pytest.raises(IndexRejected):
            await world.run(source)
    assert await world.indexes() == [world.alias]


async def _locks_held(world: World) -> int:
    rows = await world.rows(
        "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
        "WHERE l.locktype = 'advisory' AND d.datname = current_database()"
    )
    return int(rows[0][0])


@pytest.mark.anyio
async def test_a_job_does_nothing_while_the_index_is_held(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.run(source)
    await world.add(source, "b")
    before = await world.entries(), await world.documents()
    transport = Recording()
    client = OpenSearchClient(world.settings, transport)
    handler = index_job.build_handler(world.env, None, client)
    async with world.connect() as conn:
        await jobs.enqueue(conn, "index", job(source).payload, "deferred", max_attempts=1)
    caplog.set_level(logging.INFO)
    stop = asyncio.Event()
    async with world.connect() as holder, index_locks.index_lock(holder, 5):
        task = asyncio.create_task(
            worker.run(world.connect, {"index": handler}, stop, kinds=["index"], poll_seconds=0.05)
        )
        try:
            for _ in range(400):
                state = (await world.rows("SELECT state FROM jobs"))[0][0]
                if state == "succeeded":
                    break
                await asyncio.sleep(0.05)
        finally:
            stop.set()
            await task
            await client.aclose()
    assert state == "succeeded"
    assert transport.requests == []
    assert (await world.entries(), await world.documents()) == before
    deferred = [r for r in caplog.records if r.getMessage() == "index_deferred"]
    assert [(r.levelname, r.__dict__["fields"]) for r in deferred] == [("INFO", {})]
    assert await _locks_held(world) == 0


@pytest.mark.anyio
async def test_jobs_share_the_index_lock(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    async with world.connect() as conn, index_locks.shared_index_lock(conn) as granted:
        assert granted
        await world.run(source)
    assert len(await world.entries()) == 1
    assert await _locks_held(world) == 0
