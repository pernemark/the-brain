"""New texts do not wait for an open gain (``docs/work/M12-127.md``, amendment of 2027-01-01).

SYNTHETIC FIXTURES: real PostgreSQL and OpenSearch, the real ``reconcile``, the real worker with the
registered pipeline handlers, and the document search; the fake connector and content store.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import httpx
import pytest

from brain.core import engine, job_registry, reconcile
from brain.core.connector_api import RateLimited
from brain.core.principals import Subject, parse_principal
from brain.search.document_search import search_documents
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import services
from brain.worker import registry as worker_registry
from tests.core.confirm_support import Calling, open_to
from tests.core.engine_support import Rig, make_job, make_rig
from tests.core.pipeline_support import triggers
from tests.search import query_support as q

pytestmark = pytest.mark.anyio

WAIT = 60.0


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    url = services.require(services.OPENSEARCH_URL).rstrip("/")
    alias = f"t-{uuid4().hex[:16]}"
    try:
        async with make_rig(
            engine_url,
            connector_cls=Calling,
            search_url=url,
            search_index=alias,
            search_index_replicas=0,
        ) as made:
            yield made
    finally:
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=60) as client:
            found = await client.get(f"/_cat/indices/{alias}*?format=json")
            for row in found.json() if found.status_code == 200 else []:
                await client.delete(f"/{row['index']}")


async def found(rig: Rig, text: str) -> int:
    subject = Subject("user", "reader", [parse_principal(rig.principal("g"))])
    client = OpenSearchClient(rig.settings)
    try:
        async with httpx.AsyncClient(
            base_url=rig.settings.search_url, trust_env=False, timeout=60
        ) as direct:
            await direct.post(f"/{rig.settings.search_index}*/_refresh")
        async with rig.pool.connection() as conn:
            result = await search_documents(
                conn,
                subject,
                q.scope(subject, rig.source_id),
                text,
                limit=10,
                freshness=q.DAY,
                client=client,
                alias=rig.settings.search_index,
                embedder=None,
                clock=rig.clock,
            )
    finally:
        await client.aclose()
    return len(result.hits)


async def work(rig: Rig, extra: tuple[Any, ...]) -> None:
    """Run the worker until no job is queued or running."""
    stop = asyncio.Event()
    worker = asyncio.create_task(engine.run_worker(rig.env, stop, extra=extra, poll_seconds=0.01))
    try:
        async with asyncio.timeout(WAIT):
            while await rig.rows("SELECT 1 FROM jobs WHERE state IN ('queued', 'running')"):
                assert not worker.done(), "the worker stopped"
                await asyncio.sleep(0.02)
    finally:
        stop.set()
        await asyncio.wait_for(worker, WAIT)


async def test_the_last_attempt_with_an_open_gain_starts_the_pipeline(rig: Rig) -> None:
    """Mutation: ``left_open`` not read by ``kinds_after_failure``."""
    rig.add("new", b"old text", "g")
    rig.add("open", b"other text", "g", "x")
    await rig.sync()
    # the first item is written before the second is read
    settings = rig.env.settings.model_copy(update={"sync_batch_size": 1})
    rig.env = dataclasses.replace(rig.env, settings=settings)
    rig.backend.change("new", b"a heron")
    open_to(rig, "open", "g", "h")  # loses x, so it is covered in the later attempts
    assert isinstance(rig.connector, Calling)
    connector = rig.connector

    async def limited(*_: Any) -> None:
        if "open" in connector.asked[-1]:
            raise RateLimited(1)

    connector.hooks["gives"] = limited
    async with contextlib.AsyncExitStack() as resources:
        handlers = await worker_registry.job_handlers(rig.env, resources)
        after_run = tuple(h.kind for h in handlers if h.after == job_registry.AFTER_RUN)
        made = dataclasses.replace(make_job("reconcile", rig.source_id), created_at=rig.clock())
        for attempt in range(1, 6):
            assert await triggers(rig) == []
            with pytest.raises(RateLimited):
                await reconcile.reconcile(
                    rig.env, dataclasses.replace(made, attempts=attempt), after_run=after_run
                )
        assert sorted(kind for kind, *_ in await triggers(rig)) == sorted(after_run)
        assert not await rig.sees("open", "h")
        await work(rig, handlers)
    assert await found(rig, "heron") == 1
