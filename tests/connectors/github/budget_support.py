"""A request budget over the synthetic organisation, and jobs run by the real queue and worker until
they succeed (M05-21 criteria 8, 9 and 12). Synthetic data only."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.connectors.github import GitHubConnector
from brain.core import ingest, jobs, reconcile, worker
from brain.core.connector_api import FetchedItem, ItemRef, PermissionEvidence, Source
from brain.core.job_types import Job
from tests.connectors.github.app_support import captured_logs
from tests.connectors.github.org_engine_support import OrgRig
from tests.connectors.github.org_fake import FETCHING, ORG
from tests.connectors.github.rest_support import TOKEN

WAIT = 3600  # what the synthetic API says of its reset (``OrgTransport``)


@dataclass
class ItemReads:
    """The connector's item reads that were answered, in order, and the requests each took."""

    answered: list[tuple[str, str]] = field(default_factory=list)
    asked: list[tuple[str, str]] = field(default_factory=list)
    requests: Counter[str] = field(default_factory=Counter)

    def clear(self) -> None:
        self.answered.clear()
        self.asked.clear()
        self.requests.clear()

    def install(self, rig: OrgRig, monkeypatch: pytest.MonkeyPatch) -> None:
        fetch, permissions = GitHubConnector.fetch, GitHubConnector.permissions
        reads = self

        async def counted(method: str, name: str, call: Callable[[], Awaitable[Any]]) -> Any:
            before = len(rig.transport.sent)
            reads.asked.append((method, name))
            try:
                value = await call()
            finally:
                reads.requests[name] += len(rig.transport.sent) - before
            reads.answered.append((method, name))
            return value

        async def fetched(self: GitHubConnector, source: Source, ref: ItemRef) -> FetchedItem:
            token = FETCHING.set(True)
            try:
                call = counted("fetch", ref.external_id, lambda: fetch(self, source, ref))
                return await call  # type: ignore[no-any-return]
            finally:
                FETCHING.reset(token)

        async def read(self: GitHubConnector, source: Source, ref: ItemRef) -> PermissionEvidence:
            call = counted("permissions", ref.external_id, lambda: permissions(self, source, ref))
            return await call  # type: ignore[no-any-return]

        monkeypatch.setattr(GitHubConnector, "fetch", fetched)
        monkeypatch.setattr(GitHubConnector, "permissions", read)


@dataclass
class Budget:
    """``size`` requests, then the limit until the clock passes its reset; ``left`` of the first
    window may be less (another client of the same account used the rest)."""

    rig: OrgRig
    size: int
    left: int
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    reset: datetime | None = None
    met: int = 0

    def meets(self, _url: str) -> bool:
        if self.reset is not None and self.now >= self.reset:
            self.reset, self.left = None, self.size
        if self.left == 0:
            self.reset = self.reset or self.now + timedelta(seconds=WAIT)
            self.met += 1
            return True
        self.left -= 1
        return False


async def attempt(rig: OrgRig, job_id: UUID, now: datetime) -> Job:
    """The worker runs the job once at ``now``; the job afterwards."""
    stop = asyncio.Event()

    def once(handler: Callable[..., Awaitable[None]]) -> Callable[[Job], Awaitable[None]]:
        async def run(job: Job) -> None:
            stop.set()
            await handler(rig.env, job)

        return run

    handlers = {"sync": once(ingest.sync), "reconcile": once(reconcile.reconcile)}
    await asyncio.wait_for(
        worker.run(rig.pool.connection, handlers, stop, clock=lambda: now), timeout=240
    )
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        job = await jobs.get(conn, job_id)
    assert job is not None
    return job


async def enqueue(rig: OrgRig, kind: str, now: datetime) -> UUID:
    payload = {"source_id": str(rig.source_id)}
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        return await jobs.enqueue(conn, kind, payload, f"{kind}:{uuid4()}", clock=lambda: now)


async def limited_attempt(rig: OrgRig, budget: Budget, job_id: UUID) -> Job:
    """One attempt that meets the limit once and asks nothing after it: the run and the job say so,
    the job is not due before the reset, and nothing about the source is in them or in a log."""
    met = budget.met
    with captured_logs() as logs:
        job = await attempt(rig, job_id, budget.now)
    assert (job.state, job.last_error) == ("failed", "RateLimited")
    assert budget.met == met + 1
    assert budget.reset is not None
    assert job.run_after >= budget.reset
    _, status, counts = (await rig.runs())[-1]
    assert (status, counts["error_class"]) == ("failed", "RateLimited")
    await nothing_failed(rig)
    rows = [
        *await rig.rows("SELECT row_to_json(r)::text FROM sync_runs r"),
        *await rig.rows("SELECT row_to_json(j)::text FROM jobs j"),
    ]
    text = " ".join([*(row[0] for row in rows), logs.getvalue()])
    for secret in (TOKEN, ORG, "https://", "api.github.com", "x-ratelimit", *rig.model.minted):
        assert secret not in text
    return job


async def nothing_failed(rig: OrgRig) -> None:
    assert await rig.one("SELECT count(*) FROM permission_evidence WHERE status <> 'known'") == 0
    assert await rig.one("SELECT count(*) FROM asset_revisions WHERE crawl_status = 'failed'") == 0


async def complete_job(rig: OrgRig, budget: Budget, job_id: UUID) -> None:
    job = await attempt(rig, job_id, budget.now)
    assert job.state == "succeeded"
    await nothing_failed(rig)


async def complete(rig: OrgRig, budget: Budget, kind: str, *, limited: int) -> None:
    """A job of ``kind``: ``limited`` attempts meet the limit, each at the time the job is due, and
    the next one succeeds."""
    job_id = await enqueue(rig, kind, budget.now)
    rig.transport.limited = budget.meets
    for _ in range(limited):
        budget.now = (await limited_attempt(rig, budget, job_id)).run_after
    await complete_job(rig, budget, job_id)


async def stored(rig: OrgRig, *names: str) -> dict[str, Any]:
    """Each asset, its change log, revision and evidence rows (``read_at`` included)."""
    return {
        name: (
            await rig.asset(name),
            await rig.changes(name),
            await rig.current_revision(name),
            await rig.evidence_rows(name),
        )
        for name in names
    }


async def outcome(rig: OrgRig) -> dict[str, tuple[Any, ...]]:
    """What a pass made of each asset, without ids, times and keys: two passes can be compared."""
    rows = await rig.rows(
        "SELECT a.external_id, a.path, a.title, a.canonical_url, a.deleted_at IS NOT NULL, "
        "c.external_id, r.source_revision, r.crawl_status, r.content_hash, e.status, "
        "e.principals FROM assets a LEFT JOIN collections c ON c.id = a.collection_id "
        "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
        "LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id WHERE a.source_id = %s",
        rig.source_id,
    )
    return {row[0]: (*row[1:10], sorted(row[10] or [])) for row in rows}
