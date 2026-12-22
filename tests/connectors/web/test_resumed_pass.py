"""M04-5 criterion 8 (decision 6): a web pass resumed on a new connector instance re-walks its
first ``k`` steps at the configured politeness rate, inside one batch transaction, under one
lease.

The job is enqueued by hand (no scheduler) and run by ``engine.run_worker`` with a short lease
``LEASE``; the heartbeat (a third of it, on its own connection) keeps the job leased while the
batch transaction runs for longer than the lease. Synthetic pages, a loopback server, real
PostgreSQL and object store; every wait is a bounded poll.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.connectors.web import checkpoint_policy
from brain.core import connector_api, db, engine, ingest, job_types, jobs
from brain.core.engine_env import Env
from brain.core.s3_content_store import S3ContentStore
from tests.worker.support import until

from .crawl_support import Page
from .sync_support import BOUND, Rig, body_of, home, registered_web, rig, rows

pytestmark = pytest.mark.anyio

PAGES = 8  # linked pages; the pass has PAGES + 1 steps (``/`` first, then ``/p0`` ... in order)
DELAY = 0.5  # min_delay_seconds
ANSWER = 0.1  # the server's delay before each answer
RESUME_AT = 4  # k: the checkpoint of a pass interrupted after step 4 (``/``, ``/p0`` to ``/p2``)
LEASE = (
    1.2  # seconds; the re-walk takes at least RESUME_AT * DELAY = 2.0, so 5 heartbeats fall in it
)
TOLERANCE = 0.05  # seconds: the log's clock is the server thread's, taken when a request starts
PATHS = ["/"] + [f"/p{n}" for n in range(PAGES)]


def site(version: int = 1) -> dict[str, Page]:
    pages = {"/": home(*[f"p{n}" for n in range(PAGES)])}
    pages.update({f"/p{n}": body_of(f"p{n}") for n in range(PAGES - 1)})
    pages[f"/p{PAGES - 1}"] = body_of(f"p{PAGES - 1}", version)
    return pages


@contextlib.asynccontextmanager
async def engine_worker(r: Rig, **options: Any) -> AsyncIterator[asyncio.Task[None]]:
    """``engine.run_worker`` over the rig's settings: the core's jobs only, no scheduler."""
    database = db.Database(r.settings)
    await database.open()
    stop = asyncio.Event()
    try:
        env = Env(
            r.settings,
            database.connection,
            S3ContentStore(r.settings, database.connection),
            job_types.utc_now,
        )
        task = asyncio.create_task(engine.run_worker(env, stop, poll_seconds=0.05, **options))
        try:
            yield task
        finally:
            stop.set()
            await asyncio.wait_for(task, BOUND)
    finally:
        await database.close()


async def enqueue_sync(r: Rig, key: str) -> UUID:
    async with await psycopg.AsyncConnection.connect(r.url, autocommit=True) as conn:
        return await jobs.enqueue(
            conn,
            "sync",
            {"source_id": str(r.source.id)},
            key,
            clock=lambda: datetime.now(UTC),
            max_attempts=5,
        )


async def job_state(r: Rig, job_id: UUID) -> tuple[str, int]:
    async with await psycopg.AsyncConnection.connect(r.url, autocommit=True) as conn:
        job = await jobs.get(conn, job_id)
    assert job is not None
    return job.state, job.attempts


async def run_directly(r: Rig) -> None:
    """One ``sync`` without the queue: no lease and no heartbeat, so it prepares the catalog and
    the checkpoint whatever the worker under test does."""
    database = db.Database(r.settings)
    await database.open()
    try:
        env = Env(
            r.settings,
            database.connection,
            S3ContentStore(r.settings, database.connection),
            job_types.utc_now,
        )
        now = datetime.now(UTC)
        job = job_types.Job(
            uuid4(),
            "sync",
            {"source_id": str(r.source.id)},
            "m045-direct",
            "leased",
            1,
            5,
            now,
            None,
            None,
            None,
            now,
            now,
        )
        await ingest.sync(env, job)
    finally:
        await database.close()


async def new_runs(r: Rig, before: int) -> list[tuple[Any, ...]]:
    found = await rows(
        r.url,
        "SELECT status FROM sync_runs WHERE source_id = %s ORDER BY started_at",
        r.source.id,
    )
    return found[before:]


async def run_job(r: Rig, key: str, *, lease: float) -> tuple[str, int, int]:
    """Enqueue one ``sync`` job and run it with ``lease_seconds`` until it succeeded, or until it
    was leased a second time: its state, attempts and number of new ``sync_runs`` rows."""
    before = len(await new_runs(r, 0))
    job_id = await enqueue_sync(r, key)
    async with engine_worker(r, lease_seconds=lease) as task:

        async def done() -> bool:
            assert not task.done(), "the worker stopped early"
            state, attempts = await job_state(r, job_id)
            return state == "succeeded" or attempts > 1

        await until(done, BOUND)
        state, attempts = await job_state(r, job_id)
        return state, attempts, len(await new_runs(r, before))


async def catalog(r: Rig) -> dict[str, tuple[Any, ...]]:
    """What an uninterrupted pass would give: liveness, revision, content and evidence per page."""
    return {
        external_id: (a["deleted"], a["revision"], a["hash"], a["evidence"])
        for external_id, a in (await r.assets()).items()
    }


async def set_checkpoint(r: Rig, value: str) -> None:
    async with await psycopg.AsyncConnection.connect(r.url, autocommit=True) as conn:
        await conn.execute(
            "UPDATE sync_checkpoints SET checkpoint = to_jsonb(%s::text) WHERE source_id = %s",
            (value, r.source.id),
        )


async def stored_checkpoint(r: Rig) -> str:
    found = await rows(
        r.url, "SELECT checkpoint #>> '{}' FROM sync_checkpoints WHERE source_id = %s", r.source.id
    )
    return str(found[0][0])


async def interrupted_after(r: Rig, step: int) -> str:
    """The checkpoint of a pass stopped after ``step`` steps, from the connector's own format."""
    epoch, _ = checkpoint_policy.parse_checkpoint(
        connector_api.Checkpoint(await stored_checkpoint(r))
    )
    return checkpoint_policy.checkpoint_of(epoch, step).value


async def test_resumed_pass_rewalks_politely_under_one_lease(tmp_path: Path) -> None:
    with registered_web():
        async with rig(
            tmp_path,
            pages=site(),
            delay=ANSWER,
            config={"batch_pages": 1, "min_delay_seconds": DELAY},
        ) as r:
            await run_directly(r)
            first = await catalog(r)
            assert len(first) == PAGES + 1
            await set_checkpoint(r, await interrupted_after(r, RESUME_AT))
            marker = len(r.server.log())
            outcome = await run_job(r, "m045-resumed", lease=LEASE)
            # one lease, one run: without the heartbeat the job is leased (and run) again
            assert outcome == ("succeeded", 1, 1)

            log = r.server.log()[marker:]
            assert [q.path for q in log] == ["/robots.txt", *PATHS]
            pages = log[1:]
            gaps = [b.at - a.at for a, b in itertools.pairwise(pages)]
            assert min(gaps) >= DELAY - TOLERANCE, gaps

            # Only the steps from k on produced change rows; the first k were not reported again.
            rewalked = {r.url_of(path) for path in PATHS[:RESUME_AT]}
            for path in PATHS:
                kinds = [kind for kind, _ in await r.changes(r.url_of(path))]
                assert len(kinds) == (1 if r.url_of(path) in rewalked else 2), (path, kinds)
            assert await catalog(r) == first


async def test_resumed_pass_catalog_equals_uninterrupted(tmp_path: Path) -> None:
    with registered_web():
        config = {"batch_pages": 1, "min_delay_seconds": 0}
        async with rig(tmp_path / "resumed", pages=site(), config=config) as r:
            await run_directly(r)
            r.server.pages.update(site(2))  # the last page changes after the first pass
            await set_checkpoint(r, await interrupted_after(r, RESUME_AT))
            assert await run_job(r, "m045-resumed", lease=LEASE) == ("succeeded", 1, 1)
            resumed = await catalog(r)
            changes = {p: await r.changes(r.url_of(p)) for p in PATHS}
        async with rig(tmp_path / "whole", pages=site(), config=config) as w:
            await run_directly(w)
            w.server.pages.update(site(2))
            await run_directly(w)
            whole = await catalog(w)

        def by_path(found: dict[str, tuple[Any, ...]], base: str) -> dict[str, tuple[Any, ...]]:
            return {key.removeprefix(base): value for key, value in found.items()}

        assert by_path(resumed, r.server.base) == by_path(whole, w.server.base)
        last = changes[f"/p{PAGES - 1}"]
        assert [kind for kind, _ in last] == ["added", "changed"]
