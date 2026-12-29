"""A deletion and a revocation, end to end (M12-2 criterion 5). The fake connector, the real
reconcile, extract and index jobs, real PostgreSQL and OpenSearch, and one clock for the jobs, the
permission decision and the scrape. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.core import connector_api, engine, jobs
from brain.core.catalog import sources
from brain.core.connector_registry import Registry
from brain.core.engine_env import Env
from brain.core.job_registry import JobHandler
from brain.core.job_types import Job
from brain.core.principals import Subject, parse_principal
from brain.extraction import adapters, extract_job
from brain.operations import ingestion_metrics as im
from brain.permissions import evaluator
from brain.search import index_job
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import services
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.testing.postgres import temporary_database
from tests.operations.support import Clock, build, operator
from tests.operations.test_catalog_metrics import exported
from tests.relationships.support import scope_for
from tests.search.support import World

pytestmark = pytest.mark.anyio

READERS = "fake:group/readers"
ADMINS = "fake:group/admins"
MINUTE = timedelta(minutes=1)
INDEXING = 7 * MINUTE


@pytest.fixture
async def world() -> AsyncIterator[World]:
    with temporary_database(services.database_url()) as url:
        found = World(url)
        try:
            yield found
        finally:
            await found.drop_indexes()


async def test_a_deletion_and_a_revocation_are_bounded_by_the_exported_values(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    env = Env(world.settings, world.connect, world.store, clock)
    backend = FakeBackend()
    # a clock that stands: a second read would be taken for a kept answer (M12-104)
    backend.at_one_moment = True
    for name in ("deleted", "revoked", "kept"):
        backend.add(name, f"docs/{name}.txt", f"synthetic {name}".encode(), principals=[READERS])
    types = Registry()
    types.register("fake", lambda: FakeConnector(backend, clock=clock))
    monkeypatch.setattr(connector_api, "get", types.get)
    async with world.connect() as conn:
        source_id = (await sources.upsert(conn, name="synthetic", connector_type="fake")).id

    search = OpenSearchClient(world.settings)
    index = index_job.build_handler(env, None, search)
    before_index: list[tuple[dict[str, Any], set[str]]] = []

    async def read_state() -> tuple[dict[str, Any], set[str]]:
        """The exported ingestion values of the reconcile kind, and the items a reader sees."""
        async with world.connect() as conn:
            await conn.set_autocommit(True)
            await operator(conn)
            rows = await (await conn.execute("SELECT external_id, id FROM assets")).fetchall()
            names = {UUID(str(found)): name for name, found in rows}
            reader = Subject("user", "reader", [parse_principal(READERS)])
            seen = await evaluator.visible(
                conn,
                reader,
                scope_for(reader, source_id),
                names,
                freshness=evaluator.freshness_from_settings(world.settings),
                clock=clock,
            )
        harness = build(world.connect.url, clock=clock, operator_metrics_cache_seconds=0)
        response = await harness.get(harness.token())
        assert response.status_code == 200
        values = {
            name: value
            for (name, found), value in exported(response.text).items()
            if ("kind", "reconcile") in found
        }
        return values, {names[found] for found in seen}

    async def timed_index(job: Job) -> None:
        before_index.append(await read_state())
        clock.now += INDEXING
        await index(job)

    extra = (
        JobHandler(
            extract_job.JOB_KIND,
            extract_job.build_handler(env, adapters.production_extractors(world.settings)),
            extract_job.JOB_AFTER,
        ),
        JobHandler(index_job.JOB_KIND, timed_index, index_job.JOB_AFTER),
    )
    stop = asyncio.Event()
    worker = asyncio.create_task(
        engine.run_worker(env, stop, extra=extra, poll_seconds=0.01, lease_seconds=3600)
    )

    async def reconcile(number: int) -> None:
        async with world.connect() as conn:
            await jobs.enqueue(
                conn,
                "reconcile",
                {"source_id": str(source_id)},
                f"reconcile:synthetic:{number}",
                max_attempts=1,
                clock=clock,
            )
        async with asyncio.timeout(60):
            while True:
                assert not worker.done()
                async with world.connect() as conn:
                    cursor = await conn.execute("SELECT kind, state FROM jobs")
                    states = await cursor.fetchall()
                assert not [row for row in states if row[1] in ("failed", "dead")], states
                if len(states) == 3 * number and all(row[1] == "succeeded" for row in states):
                    return
                await asyncio.sleep(0.02)

    try:
        await reconcile(1)
        assert (await read_state())[1] == {"deleted", "revoked", "kept"}

        clock.now += 10 * MINUTE
        changed_at = clock.now
        backend.delete("deleted")
        backend.set_permissions("revoked", [ADMINS])
        clock.now += 10 * MINUTE
        values, seen = await read_state()
        assert values[im.OBSERVED] < changed_at.timestamp()
        assert seen == {"deleted", "revoked", "kept"}  # not yet observed

        started = clock.now
        await reconcile(2)
        values, seen = before_index[-1]
        assert seen == {"kept"}  # effective with the run, before the index job (D13)
        assert values[im.OBSERVED] == started.timestamp() > changed_at.timestamp()
        assert values[im.WAITING] == 0

        values, seen = await read_state()
        assert seen == {"kept"}
        assert values[im.LAG] == (clock.now - started).total_seconds() == INDEXING.total_seconds()
        assert im.WAITING not in values
    finally:
        stop.set()
        await asyncio.wait_for(worker, 60)
        await search.aclose()
