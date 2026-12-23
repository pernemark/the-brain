"""A rate limit of the source in the middle of a sync and of a reconcile (M06-9 criteria 5 and 6).

Synthetic. Real PostgreSQL, the real queue, worker and handlers; visibility is asked of
``brain.permissions``."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import ingest, jobs, worker
from brain.core.connector_api import RateLimited
from brain.core.job_types import Job
from tests.core.jobs_support import T0, FakeClock

from .engine_support import SiteRig
from .model import ALL_ITEMS, Pairs
from .server import group

pytestmark = pytest.mark.anyio
STAFF, DEVS = group("staff"), group("devs")
WAIT = 3600


class From:
    """The site is limited from the first request that holds ``text``, until ``off``."""

    def __init__(self, rig: SiteRig, text: str) -> None:
        self.text = text
        self.met = False
        self.late = 0
        self.asked: list[str] = []
        self.off = False
        rig.transport.limit = self

    def __call__(self, url: str) -> Pairs | None:
        self.asked.append(url)
        if self.off:
            return None
        self.late += self.met
        self.met = self.met or self.text in url
        return (("Retry-After", str(WAIT)),) if self.met else None


FETCH, PERMISSIONS = "?expand=body.storage", "?expand=space%2Cversion%2Cancestors"


async def _work(
    rig: SiteRig, conn: psycopg.AsyncConnection[Any], job_id: UUID, at: datetime
) -> Job:
    """The worker runs the source's sync job once at ``at``."""
    stop = asyncio.Event()

    async def handler(job: Job) -> None:
        stop.set()
        await ingest.sync(rig.env, job)

    clock = FakeClock(at)
    await asyncio.wait_for(
        worker.run(rig.pool.connection, {"sync": handler}, stop, clock=clock), timeout=60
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


@pytest.mark.parametrize("read", [FETCH, PERMISSIONS], ids=["fetch", "permissions"])
async def test_a_limit_in_the_middle_of_a_sync(rig: SiteRig, read: str) -> None:
    await rig.sync()
    for ident in ("1001", "1003", "1005"):
        rig.model.edit(ident)
    checkpoint = await rig.checkpoint()
    untouched = [i for i in ALL_ITEMS if i != "1001"]
    before = {ident: await _state(rig, ident) for ident in untouched}
    limit = From(rig, f"/content/1003{read}")
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        payload = {"source_id": str(rig.source_id)}
        job_id = await jobs.enqueue(conn, "sync", payload, "m06-9", clock=FakeClock())
        job = await _work(rig, conn, job_id, T0)

        assert (job.state, job.last_error) == ("failed", "RateLimited")
        assert job.run_after >= T0 + timedelta(seconds=WAIT)
        _, status, counts = (await rig.runs())[-1]
        assert (status, counts["error_class"]) == ("failed", "RateLimited")
        assert limit.met
        assert limit.late == 0
        assert await rig.checkpoint() == checkpoint
        assert await rig.current_revision("1001") == ("2", "fetched")
        assert {ident: await _state(rig, ident) for ident in untouched} == before
        for ident in ALL_ITEMS:
            assert await rig.visible(ident, STAFF), ident

        limit.off = True
        limit.asked.clear()
        job = await _work(rig, conn, job_id, job.run_after)
        assert job.state == "succeeded"
    read_again = {
        url.split("/rest/api/content/")[1].split("?")[0]
        for url in limit.asked
        if "/rest/api/content/" in url and "/search?" not in url and FETCH in url
    }
    assert read_again == {"1003", "1005"}
    assert (await rig.runs())[-1][1] == "succeeded"
    assert await rig.checkpoint() != checkpoint
    for ident in ("1001", "1003", "1005"):
        assert await rig.current_revision(ident) == ("2", "fetched")
        assert await rig.visible(ident, STAFF)


@pytest.mark.parametrize("read", [FETCH, PERMISSIONS], ids=["fetch", "permissions"])
async def test_a_limit_in_the_middle_of_a_reconcile(rig: SiteRig, read: str) -> None:
    """1002 is restricted, so it, 1003 and the attachment under 1003 are revoked for staff; 1006 is
    trashed; 1005 meets the limit. The items are read in the order of the reconcile before (M05-22):
    1101 and its attachment come after 1005 and are not reached."""
    await rig.sync()
    await rig.reconcile()
    rig.model.restrict("1002", groups=["devs"])
    rig.model.trash("1006")
    rig.model.edit("1005")
    reached = ("1001", "1002", "1003", "att2001", "att2002", "1004")
    untouched = [i for i in ALL_ITEMS if i not in (*reached, "1006")]
    before = {ident: await _state(rig, ident) for ident in untouched}
    limit = From(rig, f"/content/1005{read}")
    with pytest.raises(RateLimited) as caught:
        await rig.reconcile()
    assert caught.value.retry_after == WAIT
    assert limit.late == 0
    assert (await rig.runs())[-1][1] == "failed"
    for ident in ("1002", "1003", "att2001"):
        assert not await rig.visible(ident, STAFF), ident
        assert await rig.visible(ident, DEVS), ident
    for ident in ("1001", "att2002", "1004"):
        assert await rig.visible(ident, STAFF), ident
    assert {ident: await _state(rig, ident) for ident in untouched} == before
    for ident in untouched:
        assert await rig.visible(ident, STAFF), ident
    for ident in ALL_ITEMS:
        assert (await rig.asset(ident))[2] is (ident == "1006"), ident

    limit.off = True
    await rig.reconcile()
    assert (await rig.runs())[-1][1] == "succeeded"
    assert not await rig.visible("att2001", STAFF)
    assert await rig.current_revision("1005") == ("2", "fetched")
    assert await rig.visible("1005", STAFF)
