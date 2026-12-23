"""A 429 in the middle of a real sync and reconcile (M06-10 criteria 5 and 6). Synthetic.

Real PostgreSQL, the real queue, worker and handlers. Visibility is decided only through
``brain.permissions``. The source answers 429 from the chosen request on.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import ingest, jobs, reconcile, worker
from brain.core.job_types import Job

from .engine_support import SiteRig
from .server import group
from .site import ALL_ITEMS, PROJECTS, SourceLimit

pytestmark = pytest.mark.anyio
STAFF, DEVS = group("staff"), group("devs")
WAIT = 3600
FETCH, PERMISSIONS = "?fields=project%2Carchived%2Csummary", "?fields=project%2Carchived%2Creporter"
CHANGED = tuple(i for i in ALL_ITEMS if i not in PROJECTS)
# The edited issues, in the order ``changes`` gives them; the limit is met at the second.
APPLIED = ("20001", "comment:30001", "comment:30002")
MET = ("20005", "comment:30005")
BEHIND = ("20006", "comment:30006", "21002")
# What ``discover`` lists before ALPHA-5, and what the source no longer has.
BEFORE_ISSUES = ("project:10000", "20001", "20002", "20003", "20004")
BEFORE_MET = (*BEFORE_ISSUES, "comment:30001", "comment:30002", "comment:30003", "comment:30004")
DELETED = ("20009", "comment:30009")


async def _attempt(rig: SiteRig, job_id: UUID, now: datetime) -> Any:
    """The worker runs the job once at ``now``; returns the job afterwards."""
    stop = asyncio.Event()

    def once(handler: Callable[..., Awaitable[None]]) -> Callable[[Job], Awaitable[None]]:
        async def run(job: Job) -> None:
            stop.set()
            await handler(rig.env, job)

        return run

    handlers = {"sync": once(ingest.sync), "reconcile": once(reconcile.reconcile)}
    await asyncio.wait_for(
        worker.run(rig.pool.connection, handlers, stop, clock=lambda: now), timeout=60
    )
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        return await jobs.get(conn, job_id)


async def _enqueue(rig: SiteRig, kind: str, now: datetime) -> UUID:
    payload = {"source_id": str(rig.source_id)}
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        return await jobs.enqueue(conn, kind, payload, f"{kind}:{uuid4()}", clock=lambda: now)


async def _state(rig: SiteRig, items: tuple[str, ...]) -> dict[str, Any]:
    """The asset, its change log, current revision and evidence rows (``read_at`` included)."""
    return {
        item: (
            await rig.asset(item),
            await rig.changes(item),
            await rig.current_revision(item),
            await rig.evidence_rows(item),
        )
        for item in items
    }


async def _live(rig: SiteRig) -> set[str]:
    found = await rig.rows("SELECT external_id FROM assets WHERE deleted_at IS NULL")
    return {row[0] for row in found}


async def _limited(rig: SiteRig, job_id: UUID, now: datetime) -> None:
    job = await _attempt(rig, job_id, now)
    assert (job.state, job.last_error) == ("failed", "RateLimited")
    assert job.run_after >= now + timedelta(seconds=WAIT)
    _, status, counts = (await rig.runs())[-1]
    assert (status, counts["error_class"]) == ("failed", "RateLimited")


def _limit(rig: SiteRig, at: str) -> SourceLimit:
    rig.transport.limit = SourceLimit(at, str(WAIT))
    return rig.transport.limit


@pytest.mark.parametrize("read", [FETCH, PERMISSIONS], ids=["fetch", "permissions"])
async def test_sync(rig: SiteRig, read: str) -> None:
    await rig.sync()
    for issue in ("20001", "20005", "20006", "21002"):
        rig.model.edit(issue)
    old = {item: await rig.current_revision(item) for item in (*APPLIED, *MET, *BEHIND)}
    others = tuple(item for item in CHANGED if item not in APPLIED)
    before, checkpoint = await _state(rig, others), await rig.checkpoint()
    limit = _limit(rig, "/issue/20005" + read)
    now = datetime.now(UTC)
    job_id = await _enqueue(rig, "sync", now)

    await _limited(rig, job_id, now)
    assert limit.met is not None
    assert limit.late == []
    assert await _state(rig, others) == before
    assert await rig.checkpoint() == checkpoint
    for item in APPLIED:
        assert await rig.current_revision(item) != old[item]
    for item in (*MET, *BEHIND):
        assert await rig.visible(item, STAFF)
    assert await rig.visible("20001", STAFF)

    rig.transport.limit = None
    rig.transport.asked.clear()
    job = await _attempt(rig, job_id, now + timedelta(seconds=WAIT + 60))
    assert job.state == "succeeded"
    asked = rig.transport.urls_asked()
    assert not [url for url in asked if "/issue/20001?" in url or "/issue/ALPHA-1?" in url]
    assert [url for url in asked if "/issue/20005" + FETCH in url]
    for item in (*MET, *BEHIND):
        assert await rig.current_revision(item) != old[item]
        assert (await rig.current_evidence(item))[0] == "known"
    assert await rig.checkpoint() != checkpoint


async def test_reconcile(rig: SiteRig) -> None:
    await rig.sync()
    await rig.reconcile()
    read = ("20001", "comment:30001", "20002", "20003")
    for item in (*read, *MET):
        assert await rig.visible(item, DEVS)
    rig.model.projects["10000"].role_groups.clear()  # a revocation
    rig.model.delete("20009")
    waiting = tuple(i for i in ALL_ITEMS if i not in (*BEFORE_MET, *DELETED))
    before = await _state(rig, waiting)
    limit = _limit(rig, "/issue/20005" + PERMISSIONS)
    now = datetime.now(UTC)
    job_id = await _enqueue(rig, "reconcile", now)

    await _limited(rig, job_id, now)
    assert limit.met is not None
    assert limit.late == []
    for item in read:
        assert not await rig.visible(item, DEVS)
        assert await rig.visible(item, STAFF)
    assert await _state(rig, waiting) == before
    for item in MET:
        assert await rig.visible(item, DEVS)
    assert await _live(rig) == set(ALL_ITEMS) - set(DELETED)

    rig.transport.limit = None
    job = await _attempt(rig, job_id, now + timedelta(seconds=WAIT + 60))
    assert job.state == "succeeded"
    for item in (*read, *MET):
        assert not await rig.visible(item, DEVS)
        assert await rig.visible(item, STAFF)
    assert await _live(rig) == set(ALL_ITEMS) - set(DELETED)
