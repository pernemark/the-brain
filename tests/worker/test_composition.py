"""End to end through the composition root (M04-12 criterion 6): real PostgreSQL and the real
object store (``S3ContentStore``, the default store factory), the fake connector of
``brain.testing`` registered through ``composition.run``, and a fake pipeline kind registered
through a test ``job_handlers``.

The connector type, its principal namespace and the pipeline kind are unique per test: the
module-level connector registry cannot forget a type. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import sources
from brain.core.engine_env import Env
from brain.core.job_registry import AFTER_RUN, JobHandler
from brain.core.job_types import Job
from brain.core.pipeline_trigger import trigger_payload
from brain.testing import services
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.worker import composition
from tests.core.content_store_support import S3Backdoor, new_bucket_name
from tests.worker.support import settings_for, store_secrets, until

pytestmark = pytest.mark.anyio
BOUND = 60.0  # seconds for the scheduled sync and its pipeline job


@pytest.fixture
def bucket() -> Iterator[tuple[str, str]]:
    """(endpoint, bucket) of a bucket of this test on the ``BRAIN_TEST_S3_*`` store."""
    endpoint = services.require(services.S3_ENDPOINT)
    name = new_bucket_name()
    backdoor = S3Backdoor(endpoint, name)
    backdoor.create_bucket()
    yield endpoint, name
    with contextlib.suppress(Exception):
        backdoor.drop_bucket()


async def rows(url: str, query: str, *params: Any) -> list[tuple[Any, ...]]:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        cursor = await conn.execute(query.encode(), params)
        return [tuple(row) for row in await cursor.fetchall()]


async def test_a_registered_connector_is_synced_and_its_pipeline_kind_runs(
    own_database_url: str, bucket: tuple[str, str], tmp_path: Path
) -> None:
    suffix = uuid4().hex[:8]
    connector_type, kind = f"we{suffix}", f"wk_{suffix}"
    backend = FakeBackend()
    backend.add("a", "docs/a.txt", b"synthetic text", principals=[f"{connector_type}:group/g"])
    connector = FakeConnector(
        backend, connector_type=connector_type, principal_namespaces=frozenset({connector_type})
    )
    endpoint, bucket_name = bucket
    settings = settings_for(
        own_database_url,
        tmp_path / "secrets",
        scheduler_tick_seconds=1,
        content_store_endpoint=endpoint,
        content_store_bucket=bucket_name,
    )
    store_secrets(
        tmp_path / "secrets",
        services.require(services.S3_ACCESS_KEY),
        services.require(services.S3_SECRET_KEY),
    )
    async with await psycopg.AsyncConnection.connect(own_database_url, autocommit=True) as conn:
        source = await sources.upsert(
            conn,
            name=f"worker-{suffix}",
            connector_type=connector_type,
            schedule="*/5 * * * *",
            reconcile_schedule="0 3 * * *",
        )

    triggered: list[UUID] = []
    closed: list[str] = []

    async def job_handlers(
        env: Env, resources: contextlib.AsyncExitStack
    ) -> tuple[JobHandler, ...]:
        del env

        async def close() -> None:
            closed.append("resource")

        resources.push_async_callback(close)

        async def run(job: Job) -> None:
            triggered.append(trigger_payload(job).run_id)

        return (JobHandler(kind, run, AFTER_RUN),)

    stop = asyncio.Event()
    task = asyncio.create_task(
        composition.run(
            settings,
            stop,
            connectors=((connector_type, lambda: connector),),
            job_handlers=job_handlers,
        )
    )

    async def done() -> list[str]:
        runs = await rows(
            own_database_url,
            "SELECT id FROM sync_runs WHERE source_id = %s AND status = 'succeeded'",
            source.id,
        )
        piped = await rows(
            own_database_url,
            "SELECT payload->>'run_id' FROM jobs WHERE kind = %s AND state = 'succeeded'",
            kind,
        )
        return sorted({str(r[0]) for r in runs} & {str(p[0]) for p in piped})

    try:

        async def ready() -> bool:
            assert not task.done(), "the worker stopped early"
            return bool(await done())

        await until(ready, BOUND)
    finally:
        stop.set()
        await asyncio.wait_for(task, BOUND)
    assert closed == ["resource"]
    finished = await done()
    assert {str(run) for run in triggered} >= set(finished)
    # Every connector is registered before ``serve`` starts: the first attempt of every job of the
    # source succeeds (a type registered late fails its first sync, and that job is retried).
    attempts = await rows(
        own_database_url,
        "SELECT kind, state, attempts, last_error FROM jobs WHERE payload->>'source_id' = %s",
        str(source.id),
    )
    assert attempts
    assert all(row[2] == 1 and row[3] is None for row in attempts), attempts
    stored = await rows(own_database_url, "SELECT count(*) FROM content_objects")
    assert stored[0][0] >= 1, "the sync stored the item in the real object store"
