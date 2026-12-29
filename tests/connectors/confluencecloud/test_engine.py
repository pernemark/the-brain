"""Sync and reconcile through the engine: an expired token deletes nothing (M06-15 criterion 1)
and a rate limit leaves what was not read as it was (criterion 6). Synthetic. Real PostgreSQL, the
real queue, worker and handlers; visibility is asked of ``brain.permissions``."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import ingest, jobs, worker
from brain.core.connector_api import ConnectorError, RateLimited
from brain.core.job_types import Job
from tests.core.jobs_support import T0, FakeClock

from .engine_support import SiteRig
from .server import Model, group, user

pytestmark = pytest.mark.anyio
STAFF = group("staff")
ALL = ("10", "11", "blog20", "12", "13", "att30")
WAIT = 3600


@pytest.mark.parametrize("when", ["first", "middle", "end"])
async def test_an_expired_token_deletes_nothing(rig: SiteRig, when: str) -> None:
    await rig.sync()
    await rig.reconcile()
    cloud = rig.cloud
    model = cloud.model
    empty = Model(spaces=model.spaces)
    before = {ident: await rig.asset(ident) for ident in ALL}

    for run in (rig.sync, rig.reconcile):
        cloud.account = {"type": "known", "accountId": "u-bot"}
        cloud.model = model
        cloud.sent.clear()

        async def expire(path: str) -> None:
            listings = ("/pages", "/blogposts", "/search")
            if (
                when == "first"
                or (when == "middle" and path.endswith(listings))
                or (when == "end" and path.endswith("/search"))
            ):
                cloud.account = {"type": "anonymous"}
                cloud.model = empty

        cloud.hook = expire
        with pytest.raises(ConnectorError):
            await run()
        assert (await rig.runs())[-1][1] == "failed"
        assert {ident: await rig.asset(ident) for ident in ALL} == before
    for ident in ALL:
        assert await rig.visible(ident, STAFF), ident


async def _work(
    rig: SiteRig, conn: psycopg.AsyncConnection[Any], job_id: UUID, at: datetime
) -> Job:
    """The worker runs the source's sync job once at ``at``."""
    stop = asyncio.Event()

    async def handler(job: Job) -> None:
        stop.set()
        await ingest.sync(rig.env, job)

    await asyncio.wait_for(
        worker.run(rig.pool.connection, {"sync": handler}, stop, clock=FakeClock(at)), timeout=60
    )
    found = await jobs.get(conn, job_id)
    assert found is not None
    return found


async def _state(rig: SiteRig, ident: str) -> tuple[object, ...]:
    return (
        await rig.asset(ident),
        await rig.changes(ident),
        await rig.current_revision(ident),
        await rig.evidence_rows(ident),  # ``read_at`` included
    )


class From:
    """The site is limited from the first request of the kind for page 12, until ``off``."""

    def __init__(self, rig: SiteRig, read: str) -> None:
        self.read = read
        self.cloud = rig.cloud
        self.met = False
        self.late = 0
        self.off = False
        rig.cloud.limit = self

    def __call__(self, path: str) -> tuple[tuple[str, str], ...] | None:
        if self.off:
            return None
        url = self.cloud.sent[-1].url
        self.late += self.met
        wanted = url.endswith("/pages/12?body-format=storage")
        if self.read == "permissions":
            wanted = url.endswith("/pages/12")
        self.met = self.met or wanted
        return (("Retry-After", str(WAIT)),) if self.met else None


def _edit(rig: SiteRig, *idents: str) -> None:
    for ident in idents:
        rig.cloud.model.nodes[ident].version += 1
        rig.cloud.model.nodes[ident].body = "<p>edited</p>"


@pytest.mark.parametrize("read", ["fetch", "permissions"])
async def test_a_limit_in_the_middle_of_a_sync(rig: SiteRig, read: str) -> None:
    await rig.sync()
    _edit(rig, "10", "12", "13")
    checkpoint = await rig.checkpoint()
    untouched = [i for i in ALL if i != "10"]
    before = {ident: await _state(rig, ident) for ident in untouched}
    limit = From(rig, read)
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        payload = {"source_id": str(rig.source_id)}
        job_id = await jobs.enqueue(conn, "sync", payload, "m06-15", clock=FakeClock())
        job = await _work(rig, conn, job_id, T0)

        assert (job.state, job.last_error) == ("failed", "RateLimited")
        assert job.run_after >= T0 + timedelta(seconds=WAIT)
        _, status, counts = (await rig.runs())[-1]
        assert (status, counts["error_class"]) == ("failed", "RateLimited")
        assert limit.met
        assert limit.late == 0
        assert await rig.checkpoint() == checkpoint
        assert {ident: await _state(rig, ident) for ident in untouched} == before
        for ident in ALL:
            assert await rig.visible(ident, STAFF), ident

        limit.off = True
        job = await _work(rig, conn, job_id, job.run_after)
        assert job.state == "succeeded"
    assert await rig.checkpoint() != checkpoint
    for ident in ("10", "12", "13"):
        assert (await rig.current_revision(ident))[1] == "fetched"
        assert await rig.visible(ident, STAFF)


@pytest.mark.parametrize("read", ["fetch", "permissions"])
async def test_a_limit_in_the_middle_of_a_reconcile(rig: SiteRig, read: str) -> None:
    """11 is restricted to ``leads`` before the limit is met at 12; 13 is gone at the source."""
    await rig.sync()
    await rig.reconcile()
    node = rig.cloud.model.nodes["11"]
    node.state, node.readers = "VIEW_RESTRICTED", [("group", "leads")]
    rig.cloud.model.nodes["13"].status = "trashed"
    _edit(rig, "12")
    before = await _state(rig, "12")
    limit = From(rig, read)
    with pytest.raises(RateLimited) as caught:
        await rig.reconcile()
    assert caught.value.retry_after == WAIT
    assert limit.met
    assert limit.late == 0
    assert (await rig.runs())[-1][1] == "failed"
    assert not await rig.visible("11", STAFF)
    assert await rig.visible("11", user("u-cat"))
    assert await rig.current_revision("12") == before[2]
    for ident in ALL:
        assert (await rig.asset(ident))[2] is (ident == "13"), ident

    limit.off = True
    await rig.reconcile()
    assert (await rig.runs())[-1][1] == "succeeded"
    assert await rig.visible("12", STAFF)
