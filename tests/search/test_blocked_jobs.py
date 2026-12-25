"""A job on a nearly full disk says so, and recovers without a hand (M12-87 criteria 3 and 4).
The real queue, engine, PostgreSQL and OpenSearch; the node's refusal is scripted, as it gave it.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import traceback
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Final
from uuid import uuid4

import httpx
import pytest

from brain.core import engine, jobs, retry_policy
from brain.core.job_registry import AFTER_RUN, JobHandler
from brain.core.job_types import Job
from brain.extraction import extract_job
from brain.extraction.extractor import Extractors
from brain.search import index_job
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.engine_support import Rig, make_rig
from tests.extraction.job_support import Adapter, document
from tests.search import blocked_support as blocked
from tests.search.rebuild_support import Hooked
from tests.search.support import World

pytestmark = pytest.mark.anyio

MARK: Final = "zz-canary-8713"
HANG: Final = 60.0  # a guard against a test that would wait for ever; nothing is decided by it


class FullDisk(Hooked):
    """The real node; while ``at`` is set it refuses that request as it does on a full disk."""

    def __init__(self, at: str | None) -> None:
        self.at = at
        self.refused = 0

        async def before(request: httpx.Request) -> httpx.Response | None:
            answer = self._answer(request)
            self.refused += answer is not None
            return answer

        super().__init__(before)

    def _answer(self, request: httpx.Request) -> httpx.Response | None:
        path, method = request.url.path, request.method
        reason = f"index [{MARK}] blocked by: [{MARK}];"
        if self.at == "create" and method == "PUT" and path.count("/") == 1:
            return blocked.new_index_refused(reason)
        if self.at == "alias" and method == "POST" and path == "/_aliases":
            return blocked.write_refused(reason)
        if self.at == "bulk" and path == "/_bulk":
            return blocked.items_refused(request, reason)
        return None


@dataclass
class Platform:
    """The core's worker with the extract and index jobs; ``world`` reads the index."""

    rig: Rig
    world: World
    disk: FullDisk
    raised: list[BaseException]

    async def job(self, state: str, attempts: int) -> Job:
        """The one index job that is in ``state`` after ``attempts`` attempts."""
        async with asyncio.timeout(HANG):
            while True:
                found = await self.rig.rows(
                    "SELECT id FROM jobs WHERE kind = 'index' AND state = %s AND attempts = %s",
                    state,
                    attempts,
                )
                if found:
                    ((job_id,),) = found
                    async with self.rig.env.connect() as conn:
                        job = await jobs.get(conn, job_id)
                    assert job is not None
                    return job
                await asyncio.sleep(0.01)

    async def due(self, job: Job) -> None:
        """Its next attempt may run now: the queue's clock of the rig all but stands still."""
        await self.rig.rows("UPDATE jobs SET run_after = '2000-01-01Z' WHERE id = %s", job.id)

    async def sync(self) -> None:
        async with self.rig.env.connect() as conn:
            payload = {"source_id": str(self.rig.source_id)}
            await jobs.enqueue(conn, "sync", payload, f"sync:{uuid4()}", clock=self.rig.clock)


@pytest.fixture
async def platform(request: pytest.FixtureRequest) -> AsyncIterator[Platform]:
    url = services.require(services.OPENSEARCH_URL).rstrip("/")
    alias = f"t-{uuid4().hex[:16]}"
    values: dict[str, Any] = {
        "search_url": url,
        "search_index": alias,
        "search_index_replicas": 0,
    }
    with temporary_database(services.database_url()) as database:
        async with make_rig(database, **values) as rig:
            world = World(database)
            world.alias, world.settings = alias, rig.settings
            disk = FullDisk(request.param)
            client = OpenSearchClient(rig.settings, disk)
            index = index_job.build_handler(rig.env, None, client)
            raised: list[BaseException] = []

            async def recording(job: Job) -> None:
                try:
                    await index(job)
                except Exception as error:
                    raised.append(error)
                    raise

            extract = extract_job.build_handler(rig.env, Extractors((Adapter(),)))
            handlers = (
                JobHandler(extract_job.JOB_KIND, extract, AFTER_RUN),
                JobHandler(index_job.JOB_KIND, recording, index_job.JOB_AFTER),
            )
            rig.add("a", document("heron"))
            stop = asyncio.Event()
            task = asyncio.create_task(
                engine.run_worker(rig.env, stop, extra=handlers, poll_seconds=0.01)
            )
            try:
                yield Platform(rig, world, disk, raised)
            finally:
                stop.set()
                await asyncio.wait_for(task, HANG)
                await client.aclose()
                await world.drop_indexes()


def retried_as_always(job: Job) -> None:
    assert job.run_after == retry_policy.next_run_after(job.attempts, job.updated_at, job.id)


@pytest.mark.parametrize("platform", ["create", "alias", "bulk"], indirect=True)
async def test_the_job_says_why_and_its_next_attempt_succeeds(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    at = platform.disk.at
    await platform.sync()

    job = await platform.job("failed", 1)

    assert job.last_error == "IndexBlocked"
    retried_as_always(job)
    failures = [record for record in caplog.records if record.getMessage() == "job failed"]
    assert [record.__dict__["fields"]["error_class"] for record in failures] == ["IndexBlocked"]
    assert await platform.world.entries() == {}
    assert len(await platform.world.indexes()) == (1 if at == "bulk" else 0)  # none without alias
    logged = "".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    shown = "".join("".join(traceback.format_exception(error)) for error in platform.raised)
    row = json.dumps(await platform.rig.rows("SELECT row_to_json(j)::text FROM jobs j"))
    assert platform.disk.refused == 1
    assert platform.raised
    assert MARK not in logged + shown + row

    platform.disk.at = None
    await platform.due(job)
    await platform.job("succeeded", 2)

    assert len(await platform.world.entries()) == 1
    assert len(await platform.world.documents()) == 1


@pytest.mark.parametrize("platform", ["bulk"], indirect=True)
async def test_a_dead_job_is_made_good_by_the_next_sync(platform: Platform) -> None:
    await platform.sync()
    for attempt in range(1, 5):
        job = await platform.job("failed", attempt)
        retried_as_always(job)
        await platform.due(job)
    dead = await platform.job("dead", 5)
    assert dead.last_error == "IndexBlocked"
    assert await platform.world.entries() == {}

    platform.disk.at = None
    await platform.sync()  # nothing has changed at the source
    done = await platform.job("succeeded", 1)

    assert done.id != dead.id
    changes = await platform.rig.rows("SELECT count(*) FROM asset_changes")
    assert changes == [(1,)], "the second sync brought nothing new"
    assert len(await platform.world.entries()) == 1
    (written,) = (await platform.world.documents()).values()
    assert written["body"] == "heron"
    assert (await platform.job("dead", 5)).id == dead.id  # it stays; nobody queued it again
