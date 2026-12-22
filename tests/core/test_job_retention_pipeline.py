"""Retention keeps the pipeline keys a replay can reach (M12-9 criterion 8, decision 9). Real
PostgreSQL. Synthetic data only. Every purge here is checked against ``retention_oracle``: the keys
a replay can reach exist afterwards, and exactly the expected rows went.

Mutations (each turns the named tests red): drop clause (b) of decision 9, the origin job (test
(a)), drop clause (c), another unfinished job of the run (test (b)), drop clause (a), the run is
``running`` (test (d))."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest

from brain.config import Settings
from brain.core import job_retention, pipeline_trigger
from tests.core.maintenance_support import DAY, NOW, Db
from tests.core.retention_oracle import expected_deleted, reachable_pipeline_keys, snapshot

pytestmark = pytest.mark.anyio
OLD = NOW - 100 * DAY


async def purge_checked(db: Db) -> int:
    """Purge; require that the reachable keys survive and that the expected rows, only, went."""
    jobs, runs = await snapshot(db)
    reachable = reachable_pipeline_keys(jobs, runs)
    expected = expected_deleted(jobs, runs, NOW)
    count = await job_retention.purge(db.conn, NOW, Settings())
    remaining = await db.keys()
    assert reachable <= remaining, "a key a replay can reach was deleted"
    assert {j.key for j in jobs} - remaining == expected
    assert count == len(expected)
    return count


@dataclass
class Scenario:
    run: UUID
    origin: str
    a: str
    b: str


async def scenario(
    db: Db,
    *,
    run: str = "succeeded",
    origin: str = "succeeded",
    a: str = "succeeded",
    b: str = "succeeded",
) -> Scenario:
    """A reconcile run with its origin job and the pipeline jobs ``a`` and ``b`` (``b`` after
    ``a``), all old. A newer reconcile job exists, so the origin is not the scheduler's newest."""
    key = f"reconcile:{db.source_id}:{uuid4()}"
    run_id = await db.run(run, kind="reconcile", key=key, attempt=1, started_at=OLD)
    await db.job(key, origin, kind="reconcile", updated_at=OLD, lease_until=NOW + DAY)
    found = Scenario(
        run_id,
        key,
        pipeline_trigger.trigger_key("a", run_id),
        pipeline_trigger.trigger_key("b", run_id),
    )
    payload = {"source_id": str(db.source_id), "run_id": str(run_id)}
    await db.job(found.a, a, kind="a", updated_at=OLD, payload=payload)
    await db.job(found.b, b, kind="b", updated_at=OLD, payload=payload)
    return found


@pytest.fixture(autouse=True)
async def newer_reconcile(mdb: Db) -> None:
    await mdb.job("reconcile:marker", "queued", kind="reconcile", run_after=NOW, updated_at=NOW)


async def test_a_succeeded_run_whose_origin_job_is_running_keeps_its_trigger_and_a_replay_adds_none(
    mdb: Db,
) -> None:
    """Mutation: drop clause (b)."""
    s = await scenario(mdb, origin="running")
    await purge_checked(mdb)
    assert {s.a, s.b} <= await mdb.keys()
    before = await mdb.rows("SELECT id, state, attempts FROM jobs WHERE idempotency_key = %s", s.a)
    await pipeline_trigger.enqueue_after_run(
        mdb.conn, ("a",), mdb.source_id, s.run, clock=lambda: NOW
    )  # the origin job finishes the same run again
    assert (
        await mdb.rows("SELECT id, state, attempts FROM jobs WHERE idempotency_key = %s", s.a)
        == before
    )
    assert await mdb.one("SELECT count(*) FROM jobs WHERE idempotency_key = %s", s.a) == 1


async def test_an_unfinished_job_of_the_same_run_keeps_the_later_triggers(mdb: Db) -> None:
    """Mutation: drop clause (c)."""
    s = await scenario(mdb, a="failed")
    await purge_checked(mdb)
    assert {s.a, s.b} <= await mdb.keys()
    assert s.origin not in await mdb.keys()  # the finished origin goes: nothing replays through it


async def test_a_run_with_everything_finished_loses_all_its_jobs(mdb: Db) -> None:
    s = await scenario(mdb)
    assert await purge_checked(mdb) == 3
    keys = await mdb.keys()
    assert not ({s.origin, s.a, s.b} & keys)
    assert await mdb.one("SELECT count(*) FROM sync_runs") == 1  # run rows are never deleted


async def test_a_run_revived_to_running_keeps_its_pipeline_jobs(mdb: Db) -> None:
    """Mutation: drop clause (a)."""
    s = await scenario(mdb, run="running")
    await purge_checked(mdb)
    assert {s.a, s.b} <= await mdb.keys()
    assert s.origin not in await mdb.keys()


async def test_pipeline_jobs_of_a_missing_run_or_a_legacy_run_go(mdb: Db) -> None:
    ghost = uuid4()
    payload = {"source_id": str(mdb.source_id), "run_id": str(ghost)}
    await mdb.job(
        pipeline_trigger.trigger_key("a", ghost),
        "succeeded",
        kind="a",
        updated_at=OLD,
        payload=payload,
    )
    legacy = await mdb.run("succeeded", started_at=OLD)  # NULL job_key
    key = pipeline_trigger.trigger_key("a", legacy)
    await mdb.job(key, "dead", kind="a", updated_at=OLD, payload={**payload, "run_id": str(legacy)})
    assert await purge_checked(mdb) == 2
    assert await mdb.keys() == {"reconcile:marker"}


async def test_a_kind_with_no_pipeline_key_has_the_window_only(mdb: Db) -> None:
    await mdb.job("reindex:x", "succeeded", kind="reindex", updated_at=OLD, payload={})
    await mdb.job("reindex:y", "succeeded", kind="reindex", updated_at=NOW - 3 * DAY, payload={})
    assert await purge_checked(mdb) == 1
    assert await mdb.keys() == {"reconcile:marker", "reindex:y"}


async def test_the_replayed_enqueue_after_the_purge_may_insert_only_what_may_go(mdb: Db) -> None:
    s = await scenario(mdb, origin="running")
    await purge_checked(mdb)
    await pipeline_trigger.enqueue_after_run(
        mdb.conn, ("a", "b"), mdb.source_id, s.run, clock=lambda: NOW
    )
    assert await mdb.one("SELECT count(*) FROM jobs WHERE kind IN ('a', 'b')") == 2
