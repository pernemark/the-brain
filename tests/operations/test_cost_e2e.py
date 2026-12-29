"""Job time and fetched bytes end to end (M12-21 criterion 16). The fake connector, the real sync,
extract and index jobs, real PostgreSQL and OpenSearch. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from brain.core import connector_api, engine, jobs
from brain.core.catalog import sources
from brain.core.connector_registry import Registry
from brain.core.engine_env import Env
from brain.core.job_registry import JobHandler
from brain.extraction import adapters, extract_job
from brain.operations import cost_metrics as cost
from brain.search import index_job
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import services
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.testing.postgres import temporary_database
from tests.operations.support import Clock, build, operator
from tests.operations.test_catalog_metrics import exported
from tests.search.support import World

pytestmark = pytest.mark.anyio


@pytest.fixture
async def world() -> AsyncIterator[World]:
    with temporary_database(services.database_url()) as url:
        found = World(url)
        try:
            yield found
        finally:
            await found.drop_indexes()


async def test_sync_extract_and_index_show_attempts_and_bytes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    env = Env(world.settings, world.connect, world.store, clock)
    backend = FakeBackend()
    # a clock that stands: a second read would be taken for a kept answer (M12-104)
    backend.at_one_moment = True
    contents = [b"synthetic one", b"synthetic second"]
    for number, content in enumerate(contents):
        backend.add(f"i{number}", f"docs/{number}.txt", content, principals=["fake:group/g"])
    types = Registry()
    types.register("fake", lambda: FakeConnector(backend, clock=clock))
    monkeypatch.setattr(connector_api, "get", types.get)
    async with world.connect() as conn:
        source_id = (await sources.upsert(conn, name="synthetic", connector_type="fake")).id
        await jobs.enqueue(
            conn, "sync", {"source_id": str(source_id)}, "sync:synthetic", clock=clock
        )
    search = OpenSearchClient(world.settings)
    extra = (
        JobHandler(
            extract_job.JOB_KIND,
            extract_job.build_handler(env, adapters.production_extractors(world.settings)),
            extract_job.JOB_AFTER,
        ),
        JobHandler(
            index_job.JOB_KIND,
            index_job.build_handler(env, None, search),
            index_job.JOB_AFTER,
        ),
    )
    stop = asyncio.Event()
    worker = asyncio.create_task(
        engine.run_worker(env, stop, extra=extra, poll_seconds=0.01, lease_seconds=3600)
    )
    try:
        async with asyncio.timeout(60):
            while True:
                assert not worker.done()
                async with world.connect() as conn:
                    cursor = await conn.execute("SELECT kind, state FROM jobs")
                    states = await cursor.fetchall()
                assert not [row for row in states if row[1] in ("failed", "dead")], states
                if len(states) == 3 and all(row[1] == "succeeded" for row in states):
                    break
                await asyncio.sleep(0.02)
    finally:
        stop.set()
        await asyncio.wait_for(worker, 60)
        await search.aclose()
    async with world.connect() as conn:
        await conn.set_autocommit(True)
        await operator(conn)
    harness = build(world.connect.url, clock=clock)
    response = await harness.get(harness.token())
    assert response.status_code == 200
    values = exported(response.text)
    attempts = {
        dict(labels)["kind"]: value
        for (name, labels), value in values.items()
        if name == cost.ATTEMPTS and dict(labels)["state"] == "succeeded"
    }
    assert attempts == {"sync": 1, "extract": 1, "index": 1}
    fetched = [value for (name, _), value in values.items() if name == cost.FETCHED]
    assert fetched == [sum(len(content) for content in contents)]
