"""A reconcile whose listing takes longer to check than the lease lasts (``docs/work/M12-69.md``
criteria 2 and 3), through the real worker on real PostgreSQL.

Reading an item of the listing takes a fixed real time (:data:`ITEM_SECONDS`), in which nothing
else runs on the event loop. So how long the check takes at least does not depend on the machine,
and a lease with room for a slow one is still far shorter than the check. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import engine, jobs
from brain.core.connector_api import Discovery, Source
from brain.core.job_registry import JobHandler
from brain.core.job_types import Job
from tests.core.engine_support import HookedConnector, Rig, make_rig
from tests.core.listing_support import when_read

pytestmark = pytest.mark.anyio

ITEM_SECONDS = 0.05  # so a turn is due after every item
ITEMS = 200
LEASE = 5.0  # the check takes at least twice as long
BEAT = 1.0  # beside the check a beat takes some eight turns of the loop, about half a second
BOUND = 120.0
KEPT = ("kept", "changed", "gone")


class SlowListing(HookedConnector):
    """Its listing takes ``ITEM_SECONDS`` for each item to read, once ``slow`` is set."""

    slow = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.reads: list[float] = []  # when each item was read, by the monotonic clock

    async def discover(self, source: Source) -> Discovery:
        found: Discovery = await super().discover(source)
        if self.slow:
            for given in found.items:
                when_read(given, self._read)
        return found

    def _read(self) -> None:
        self.reads.append(time.monotonic())
        time.sleep(ITEM_SECONDS)  # it holds the loop, as the rules for a long address do


@asynccontextmanager
async def slow_rig(url: str) -> AsyncIterator[tuple[Rig, SlowListing]]:
    async with make_rig(url, connector_cls=SlowListing, worker_concurrency=2) as rig:
        connector = rig.connector
        assert isinstance(connector, SlowListing)
        yield rig, connector


async def filled(rig: Rig, count: int) -> None:
    """Three items a sync wrote, one of them then altered and one gone, and a long tail of items
    the source skips."""
    rig.backend.collection("c", "Docs")
    for name in KEPT:
        rig.backend.add(
            name, f"docs/{name}.txt", b"one", principals=[rig.principal("g")], collection="c"
        )
    await rig.sync()
    rig.backend.change("changed", b"two")
    rig.backend.delete("gone")
    for number in range(count - 2):
        name = f"s{number}"
        rig.backend.add(
            name, f"docs/{name}.bin", b"", principals=[rig.principal("g")], collection="c"
        )
        rig.backend.skipped[name] = "not indexed"


async def written(rig: Rig) -> dict[str, Any]:
    """What the source's last run wrote, without ids, times and the name of the rig's type."""
    assets = await rig.rows(
        "SELECT a.external_id, a.path, a.deleted_at IS NOT NULL, c.external_id, "
        "r.source_revision, r.crawl_status, r.reason, e.status, cardinality(e.principals) "
        "FROM assets a LEFT JOIN collections c ON c.id = a.collection_id "
        "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
        "LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.source_id = %s ORDER BY a.external_id",
        rig.source_id,
    )
    runs = await rig.runs()
    log = await rig.rows(
        "SELECT a.external_id, c.kind FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.source_id = %s ORDER BY a.external_id, c.seq",
        rig.source_id,
    )
    return {"assets": assets, "runs": runs, "log": log}


def ended(found: dict[str, Any]) -> list[tuple[str, str]]:
    return [(kind, status) for kind, status, _ in found["runs"]]


def real_clock() -> datetime:
    return datetime.now(UTC)


async def enqueue(rig: Rig, kind: str, payload: dict[str, Any]) -> UUID:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        return await jobs.enqueue(conn, kind, payload, f"{kind}-1", clock=real_clock)


async def job_of(rig: Rig, job_id: UUID) -> Job:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        found = await jobs.get(conn, job_id)
    assert found is not None
    return found


async def until(check: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(BOUND):
        while not await check():
            await asyncio.sleep(0.05)


def worker(rig: Rig, stop: asyncio.Event, *extra: JobHandler) -> asyncio.Task[None]:
    return asyncio.create_task(
        engine.run_worker(
            rig.env,
            stop,
            extra=extra,
            clock=real_clock,
            poll_seconds=0.05,
            lease_seconds=LEASE,
            heartbeat_seconds=BEAT,
        )
    )


async def test_a_check_longer_than_the_lease_ends_in_the_first_attempt(engine_url: str) -> None:
    """Mutation: no turn. Both jobs lose their lease, and the reconcile begins again."""
    async with slow_rig(engine_url) as (rig, connector), slow_rig(engine_url) as (twin, _):
        await filled(rig, ITEMS)
        await filled(twin, ITEMS)
        await twin.reconcile()  # the same listing, checked without a delay and without a worker

        beside_started, over = asyncio.Event(), asyncio.Event()

        async def beside(job: Job) -> None:
            beside_started.set()
            await over.wait()

        async def both_hold_a_lease(*args: Any) -> None:
            await beside_started.wait()

        connector.slow = True
        connector.hooks["discovered"] = both_hold_a_lease
        reconcile = await enqueue(rig, "reconcile", {"source_id": str(rig.source_id)})
        other = await enqueue(rig, "beside", {})
        stop = asyncio.Event()
        task = worker(rig, stop, JobHandler("beside", beside))
        try:

            async def reconciled() -> bool:
                assert not task.done(), "the worker stopped"
                job = await job_of(rig, reconcile)
                return job.state == "succeeded" or job.attempts > 1

            await until(reconciled)
            over.set()

            async def beside_ended() -> bool:
                return (await job_of(rig, other)).state != "running"

            await until(beside_ended)
        finally:
            over.set()
            stop.set()
            await task

        for job_id in (reconcile, other):
            job = await job_of(rig, job_id)
            assert (job.state, job.attempts) == ("succeeded", 1)
        assert len(connector.reads) == ITEMS
        assert connector.reads[-1] + ITEM_SECONDS - connector.reads[0] >= 2 * LEASE  # the check
        found = await written(rig)
        assert found == await written(twin)
        assert ended(found) == [("backfill", "succeeded"), ("reconcile", "succeeded")]
        assert len(found["assets"]) == ITEMS + 1
        assert (await rig.asset("gone"))[2] is True
        assert await rig.sees("changed")
        assert not await rig.sees("gone")


async def under_check(rig: Rig, connector: SlowListing) -> tuple[UUID, asyncio.Event, Any]:
    """The worker with a reconcile whose check has begun."""
    connector.slow = True
    reconcile = await enqueue(rig, "reconcile", {"source_id": str(rig.source_id)})
    stop = asyncio.Event()
    task = worker(rig, stop)

    async def begun() -> bool:
        assert not task.done(), "the worker stopped"
        return bool(connector.reads)

    await until(begun)
    return reconcile, stop, task


async def test_a_worker_cancelled_during_the_check_stops_and_writes_nothing(
    engine_url: str,
) -> None:
    """Mutations: no turn; a thread that goes on with the check."""
    async with slow_rig(engine_url) as (rig, connector):
        await filled(rig, ITEMS)
        before = await written(rig)
        reconcile, _, task = await under_check(rig, connector)
        at = len(connector.reads)
        assert at < ITEMS
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        read = len(connector.reads)
        # Counted in items, which cost a fixed time each: less than one second of checking.
        assert (read - at) * ITEM_SECONDS < 1
        await asyncio.sleep(5 * ITEM_SECONDS)
        assert len(connector.reads) == read
        job = await job_of(rig, reconcile)
        assert (job.state, job.attempts) == ("running", 1)  # leased again when its lease ends
        after = await written(rig)
        assert after["assets"] == before["assets"]
        assert after["log"] == before["log"]
        assert [run[:2] for run in after["runs"]] == [
            ("sync", "succeeded"),
            ("reconcile", "running"),
        ]


async def test_a_worker_told_to_stop_during_the_check_ends_the_job_first(engine_url: str) -> None:
    async with slow_rig(engine_url) as (rig, connector):
        await filled(rig, 30)
        reconcile, stop, task = await under_check(rig, connector)
        assert len(connector.reads) < 30
        stop.set()
        late = await enqueue(rig, "sync", {"source_id": str(rig.source_id)})
        await asyncio.wait_for(task, BOUND)
        assert len(connector.reads) == 30
        assert (await job_of(rig, reconcile)).state == "succeeded"
        assert (await job_of(rig, late)).state == "queued"
        assert (await rig.asset("gone"))[2] is True
