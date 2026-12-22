"""An independent statement of the retention rules (``brain.core.job_retention``, decisions 6 to 9)
in Python, to check the SQL against. Synthetic data only."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from tests.core.maintenance_support import DEAD_WINDOW, SUCCEEDED_WINDOW, Db

FINISHED = ("succeeded", "dead")
JOB_COLUMNS = "id, kind, payload, idempotency_key, state, attempts, run_after, updated_at"


@dataclass(frozen=True)
class JobRow:
    id: UUID
    kind: str
    payload: dict[str, Any]
    key: str
    state: str
    run_after: datetime
    updated_at: datetime
    raw: tuple[Any, ...]


@dataclass(frozen=True)
class RunRow:
    id: UUID
    status: str
    job_key: str | None


async def snapshot(db: Db) -> tuple[list[JobRow], dict[str, RunRow]]:
    rows = await db.rows(f"SELECT {JOB_COLUMNS} FROM jobs ORDER BY id")
    found = [JobRow(r[0], r[1], r[2], r[3], r[4], r[6], r[7], r) for r in rows]
    runs = {
        str(r[0]): RunRow(r[0], r[1], r[2])
        for r in await db.rows("SELECT id, status, job_key FROM sync_runs")
    }
    return found, runs


def reachable_pipeline_keys(jobs: list[JobRow], runs: dict[str, RunRow]) -> set[str]:
    """The ``pipeline:`` keys a replay can still reach (decision 9)."""
    by_key = {j.key: j for j in jobs}
    kept: set[str] = set()
    for job in jobs:
        if not job.key.startswith("pipeline:"):
            continue
        run_id = job.payload.get("run_id")
        run = runs.get(run_id) if isinstance(run_id, str) else None
        origin = by_key.get(run.job_key) if run is not None and run.job_key else None
        siblings = [
            p
            for p in jobs
            if p.key.startswith("pipeline:")
            and p.payload.get("run_id") == run_id
            and p.id != job.id
        ]
        if (
            (run is not None and run.status == "running")
            or (origin is not None and origin.state not in FINISHED)
            or any(p.state not in FINISHED for p in siblings)
        ):
            kept.add(job.key)
    return kept


def expected_deleted(
    jobs: list[JobRow], runs: dict[str, RunRow], now: datetime, **windows: timedelta
) -> set[str]:
    succeeded = windows.get("succeeded", SUCCEEDED_WINDOW)
    dead = windows.get("dead", DEAD_WINDOW)
    pipeline = reachable_pipeline_keys(jobs, runs)
    gone: set[str] = set()
    for job in jobs:
        window = {"succeeded": succeeded, "dead": dead}.get(job.state)
        if window is None or job.updated_at > now - window:
            continue
        if job.key.startswith("pipeline:"):
            if job.key in pipeline:
                continue
        elif job.kind in ("sync", "reconcile"):
            source = job.payload.get("source_id")
            newer = [
                n
                for n in jobs
                if n.id != job.id
                and n.kind == job.kind
                and source is not None
                and n.payload.get("source_id") == source
                and n.run_after > job.run_after
            ]
            if not newer:
                continue
        gone.add(job.key)
    return gone
