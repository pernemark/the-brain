"""Jira Cloud through the real sync and reconcile on PostgreSQL (M06-12 criteria 4, 6 and 7: the
engine criteria 5 and 6 of M06-10). Synthetic.

Real PostgreSQL, the real queue, worker and handlers. Visibility is decided only through
``brain.permissions``.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import ingest, jobs, reconcile, worker
from brain.core.job_types import Job

from .engine_support import SiteRig
from .site import G, U

pytestmark = pytest.mark.anyio

STAFF, DEVS, DAN = G("g-staff"), G("g-devs"), U("100000:dan")
ISSUES = ("20001", "20002", "20003", "20004", "21001")
COMMENTS = ("comment:30001", "comment:30002", "comment:30003", "comment:30004")
ALL_ITEMS = ("project:10000", "project:10001", *ISSUES, *COMMENTS)
WAIT = 3600
LIMITED: tuple[Any, ...] = (429, {}, (("Retry-After", str(WAIT)),))
FETCH = "?fields=project%2Csummary"
PERMISSIONS = "?fields=project%2Creporter"


async def _live(rig: SiteRig) -> set[str]:
    found = await rig.rows("SELECT external_id FROM assets WHERE deleted_at IS NULL")
    return {row[0] for row in found}


async def test_who_sees_what(rig: SiteRig) -> None:
    await rig.sync()
    await rig.reconcile()  # ``changes`` lists no project
    assert await _live(rig) == set(ALL_ITEMS)
    for item in ("project:10000", "20001", "comment:30001"):
        for who in (STAFF, DEVS, DAN):
            assert await rig.visible(item, who)
    for item in ("20004", "comment:30004"):  # secured: exactly the members of the level
        assert await rig.visible(item, DEVS)
        assert await rig.visible(item, DAN)
        for who in (STAFF, U("100000:ann-not"), U("100000:reporter"), U("100000:lead")):
            assert not await rig.visible(item, who)


@pytest.mark.parametrize("fraction", [0, 1, 2, 3], ids=["start", "quarter", "half", "last"])
async def test_an_expired_token_deletes_nothing(rig: SiteRig, fraction: int) -> None:
    await rig.sync()
    before = rig.model.requests
    await rig.reconcile()
    needed = rig.model.requests - before
    assert await _live(rig) == set(ALL_ITEMS)
    listed = rig.wire.urls_asked()[before : before + needed]
    end = [n for n, url in enumerate(listed, 1) if url.endswith("/myself")][1]  # the listing's end
    after = [0, end // 4, end // 2, end - 1][fraction]
    rig.model.expired_after = rig.model.requests + after
    with contextlib.suppress(Exception):
        await rig.reconcile()
    assert (await rig.runs())[-1][1] == "failed"
    assert await _live(rig) == set(ALL_ITEMS)
    for item in ALL_ITEMS:
        assert not (await rig.asset(item))[2]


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


async def _limited(rig: SiteRig, job_id: UUID, now: datetime) -> None:
    job = await _attempt(rig, job_id, now)
    assert (job.state, job.last_error) == ("failed", "RateLimited")
    assert job.run_after >= now + timedelta(seconds=WAIT)
    _, status, counts = (await rig.runs())[-1]
    assert (status, counts["error_class"]) == ("failed", "RateLimited")


def _edit(rig: SiteRig) -> None:
    for issue in rig.model.issues.values():
        issue.updated = "2026-02-02T10:00:00.000+0000"
        issue.description += " edited"


@pytest.mark.parametrize("read", [FETCH, PERMISSIONS], ids=["fetch", "permissions"])
async def test_a_limit_in_a_sync(rig: SiteRig, read: str) -> None:
    await rig.sync()
    _edit(rig)
    old = {item: await rig.current_revision(item) for item in ISSUES}
    before_met = ("20001", "20002")
    behind = ("20003", "20004", "21001", "comment:30003", "comment:30004")
    untouched, checkpoint = await _state(rig, behind), await rig.checkpoint()
    rig.model.override = {"/issue/20003" + read: LIMITED}
    now = datetime.now(UTC)
    job_id = await _enqueue(rig, "sync", now)

    await _limited(rig, job_id, now)
    assert await _state(rig, behind) == untouched
    assert await rig.checkpoint() == checkpoint
    for item in before_met:
        assert await rig.current_revision(item) != old[item]
    for item in behind:
        assert await rig.visible(item, STAFF if item == "21001" else DEVS)
    assert rig.wire.urls_asked()[-1].split("/rest/api/2")[1].startswith("/issue/20003" + read)

    rig.model.override = {}
    rig.wire.asked.clear()
    job = await _attempt(rig, job_id, now + timedelta(seconds=WAIT + 60))
    assert job.state == "succeeded"
    asked = rig.wire.urls_asked()
    assert not [url for url in asked if "/issue/20001" + FETCH in url]
    assert [url for url in asked if "/issue/20003" + FETCH in url]
    for item in ("20003", "20004", "21001"):
        assert await rig.current_revision(item) != old[item]
        assert (await rig.current_evidence(item))[0] == "known"
    assert await rig.checkpoint() != checkpoint


async def test_a_limit_in_a_reconcile(rig: SiteRig) -> None:
    await rig.sync()
    await rig.reconcile()
    assert await rig.visible("20001", DEVS)
    rig.model.projects["10000"].roles["10100"] = []  # a revocation
    del rig.model.issues["20002"]
    rig.model.override = {"/issue/20003" + PERMISSIONS: LIMITED}
    rig.wire.asked.clear()
    now = datetime.now(UTC)
    job_id = await _enqueue(rig, "reconcile", now)

    await _limited(rig, job_id, now)
    read = ("20001", "comment:30001")
    waiting = ("20003", "comment:30003", "21001")
    for item in read:
        assert not await rig.visible(item, DEVS)
        assert await rig.visible(item, STAFF)
    assert await rig.visible("20003", DEVS)
    assert await _live(rig) == set(ALL_ITEMS) - {"20002"}
    untouched = await _state(rig, waiting)

    rig.model.override = {}
    job = await _attempt(rig, job_id, now + timedelta(seconds=WAIT + 60))
    assert job.state == "succeeded"
    for item in (*read, "20003"):
        assert not await rig.visible(item, DEVS)
        assert await rig.visible(item, STAFF)
    assert await _state(rig, waiting) != untouched
    assert await _live(rig) == set(ALL_ITEMS) - {"20002"}
