"""Nothing else is purged (M12-9 criterion 9): ten seeds, a few hundred jobs, runs and pipeline
jobs in every state and age. After ``purge``, exactly the rows the independent oracle names are
gone, every kept row is byte-identical, and ``sync_runs`` and the catalog are unchanged.
Synthetic data."""

from __future__ import annotations

import random
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.config import Settings
from brain.core import job_retention, pipeline_trigger
from tests.core.maintenance_support import DAY, NOW, Db
from tests.core.retention_oracle import expected_deleted, snapshot

pytestmark = pytest.mark.anyio
STATES = ("queued", "running", "failed", "succeeded", "dead")
AGES = (timedelta(seconds=5), timedelta(days=2), timedelta(days=8), timedelta(days=40), 400 * DAY)
TABLES = ("sync_runs", "assets", "asset_revisions", "permission_evidence", "asset_changes",
          "coverage_items", "sync_checkpoints", "sources")  # fmt: skip


async def populate(db: Db, rnd: random.Random) -> None:
    sources = [db.source_id, uuid4(), uuid4()]
    for number in range(120):
        kind = rnd.choice(("sync", "reconcile", "other"))
        state = rnd.choice(STATES)
        due = NOW - rnd.choice(AGES) - timedelta(seconds=rnd.randrange(3600))
        await db.job(
            f"{kind}:{number}",
            state,
            kind=kind,
            run_after=due,
            updated_at=due,
            lease_until=NOW + DAY,
            source_id=rnd.choice(sources),
        )
    for number in range(40):
        run_key = f"reconcile:run:{number}"
        status = rnd.choice(("running", "succeeded", "failed"))
        owned = rnd.random() < 0.7
        run = await db.run(
            status,
            kind="reconcile",
            key=run_key if owned else None,
            attempt=1 if owned else None,
            started_at=NOW - rnd.choice(AGES),
        )
        if rnd.random() < 0.8:
            await db.job(
                run_key,
                rnd.choice(STATES),
                kind="reconcile",
                updated_at=NOW - rnd.choice(AGES),
                lease_until=NOW + DAY,
                source_id=sources[1],
            )
        await pipeline_jobs(db, rnd, run)
    for _ in range(10):  # pipeline jobs of runs that do not exist
        await pipeline_jobs(db, rnd, uuid4())


async def pipeline_jobs(db: Db, rnd: random.Random, run: UUID) -> None:
    for kind in ("a", "b", "c")[: rnd.randrange(0, 4)]:
        await db.job(
            pipeline_trigger.trigger_key(kind, run),
            rnd.choice(STATES),
            kind=kind,
            updated_at=NOW - rnd.choice(AGES),
            lease_until=NOW + DAY,
            payload={"source_id": str(db.source_id), "run_id": str(run)},
        )


async def others(db: Db) -> dict[str, list[tuple[Any, ...]]]:
    return {t: await db.rows(f"SELECT * FROM {t} ORDER BY 1") for t in TABLES}


@pytest.mark.parametrize("seed", range(10))
async def test_only_expired_unreachable_finished_jobs_are_deleted(mdb: Db, seed: int) -> None:
    await populate(mdb, random.Random(seed))
    jobs, runs = await snapshot(mdb)
    gone = expected_deleted(jobs, runs, NOW)
    assert gone, "the seed must give the purge something to do"
    kept = {j.key for j in jobs} - gone
    assert kept, "and something to keep"
    surroundings = await others(mdb)
    rows_before = {r[3]: r for r in await mdb.rows("SELECT * FROM jobs")}
    deleted = await job_retention.purge(mdb.conn, NOW, Settings())
    after, _ = await snapshot(mdb)
    assert deleted == len(gone)
    assert {j.key for j in after} == kept
    rows_after = {r[3]: r for r in await mdb.rows("SELECT * FROM jobs")}
    assert rows_after == {key: rows_before[key] for key in kept}  # kept rows byte-identical
    assert await others(mdb) == surroundings
    assert await job_retention.purge(mdb.conn, NOW, Settings()) == 0
