"""The pipeline trigger after a sync or reconcile run (M04-11 criteria 5, 6, 7 and 12).

Real PostgreSQL; the fake connector and store; no worker (the runs are called directly), so every
queued trigger stays ``queued``. Synthetic data only. An autouse fixture checks the invariant of
criterion 7 after every test: every ``pipeline:`` job names a ``succeeded`` run, and every
``succeeded`` run has exactly one job per registered kind. Its one exception, the last attempt that
leaves content behind, is in ``test_refused_trigger``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import jobs, pipeline_trigger, reconcile, reconcile_write
from brain.core.connector_api import Change, ChangeBatch, Checkpoint, ConnectorError
from brain.core.engine_errors import BatchTooLarge
from brain.core.job_types import InvalidJob, Job
from tests.core import pipeline_support as ps
from tests.core.engine_support import Rig, make_job, make_rig
from tests.core.pipeline_support import KINDS, reconcile_run, run_ids, sync, triggers
from tests.core.text_support import NUL, Scripted, scripted_rig

pytestmark = pytest.mark.anyio


class Injected(Exception):
    pass


class SourceFault(ConnectorError):
    pass


@pytest.fixture(autouse=True)
async def invariant(engine_url: str) -> AsyncIterator[None]:
    ps.TRACKED.clear()
    yield
    await ps.check_invariant()
    ps.TRACKED.clear()


@pytest.fixture
async def srig(engine_url: str) -> AsyncIterator[tuple[Rig, Scripted]]:
    async with scripted_rig(engine_url) as made:
        yield made


async def run_row(rig: Rig, run_id: UUID) -> tuple[str, dict[str, Any]]:
    found = await rig.rows("SELECT status, counts FROM sync_runs WHERE id = %s", run_id)
    return (found[0][0], found[0][1])


# ---- criterion 5: the trigger after a run -----------------------------------------------------


async def test_a_sync_run_enqueues_one_job_per_kind_with_the_runs_key_and_payload(rig: Rig) -> None:
    rig.add("a")
    await sync(rig)
    [run] = await run_ids(rig, "succeeded")
    assert [(t[0], t[1], t[2], t[3], t[4]) for t in await triggers(rig)] == [
        (
            kind,
            f"pipeline:{kind}:{run}",
            {"source_id": str(rig.source_id), "run_id": str(run)},
            "queued",
            0,
        )
        for kind in KINDS
    ]
    due = await rig.rows("SELECT run_after <= now() FROM jobs WHERE kind = 'extract'")
    assert due == [(True,)]


async def test_a_reconcile_run_enqueues_one_job_per_kind(rig: Rig) -> None:
    rig.add("a")
    await sync(rig)
    await reconcile_run(rig)
    runs = await run_ids(rig, "succeeded")
    assert len(runs) == 2
    assert len(await triggers(rig)) == 4
    reconcile_id = (await rig.rows("SELECT id FROM sync_runs WHERE kind = 'reconcile'"))[0][0]
    keys = {t[1] for t in await triggers(rig)}
    assert {f"pipeline:{k}:{reconcile_id}" for k in KINDS} <= keys


async def test_a_run_with_no_changes_triggers_too(rig: Rig) -> None:
    rig.add("a")
    await sync(rig)
    await sync(rig)  # nothing changed in the source
    assert len(await run_ids(rig, "succeeded")) == 2
    assert len(await triggers(rig)) == 4


async def test_a_sync_run_whose_only_entries_the_guard_refused_triggers(
    srig: tuple[Rig, Scripted],
) -> None:
    rig, connector = srig
    connector.script = lambda: ChangeBatch(
        [Change("added", NUL, "bad-1", "docs/bad.txt", "r-bad")], Checkpoint("1"), True
    )
    await sync(rig)
    [run] = await run_ids(rig)
    status, counts = await run_row(rig, run)
    assert (status, counts.get("refused")) == ("succeeded", 1)
    assert len(await triggers(rig)) == len(KINDS)


async def test_a_reconcile_that_only_adds_an_evidence_row_with_the_same_principals_triggers(
    rig: Rig,
) -> None:
    """M08-2 rule 6: the new current evidence row (principals unchanged, no revision change) must
    reach the terms refresh, so the reconcile run triggers exactly one job per kind."""
    rig.add("a", b"one", "g")
    await sync(rig)
    before_asset = await rig.asset("a")
    before_revision = await rig.revisions("a")
    before_rows = len(await rig.evidence_rows("a"))
    await reconcile_run(rig)
    after_asset = await rig.asset("a")
    assert after_asset[4] != before_asset[4]  # assets.current_evidence_id moved
    assert after_asset[3] == before_asset[3]  # the current revision did not
    assert await rig.revisions("a") == before_revision
    assert len(await rig.evidence_rows("a")) == before_rows + 1
    assert (await rig.current_evidence("a"))[1] == [rig.principal("g")]
    reconcile_id = (await rig.rows("SELECT id FROM sync_runs WHERE kind = 'reconcile'"))[0][0]
    mine = [t for t in await triggers(rig) if t[2]["run_id"] == str(reconcile_id)]
    assert sorted(t[0] for t in mine) == sorted(KINDS)


async def test_a_disabled_source_triggers_nothing(rig: Rig) -> None:
    await rig.rows("UPDATE sources SET enabled = false WHERE id = %s", rig.source_id)
    await sync(rig)
    await reconcile_run(rig)
    assert await run_ids(rig) == []
    assert await triggers(rig) == []


async def test_with_no_registrations_nothing_is_enqueued_and_the_run_ends_as_built(
    rig: Rig,
) -> None:
    rig.add("a")
    await sync(rig, kinds=())
    await reconcile_run(rig, kinds=())
    assert [run[1] for run in await rig.runs()] == ["succeeded", "succeeded"]
    assert await triggers(rig) == []
    assert await rig.rows("SELECT count(*) FROM jobs") == [(0,)]


async def test_the_default_after_run_is_none(rig: Rig) -> None:
    from brain.core import ingest

    rig.add("a")
    await ingest.sync(rig.env, make_job("sync", rig.source_id))
    await reconcile.reconcile(rig.env, make_job("reconcile", rig.source_id))
    assert await triggers(rig) == []


# ---- criterion 6: idempotent enqueue ----------------------------------------------------------


async def enqueue_again(rig: Rig, run_id: UUID) -> None:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        await pipeline_trigger.enqueue_after_run(
            conn, KINDS, rig.source_id, run_id, clock=rig.clock
        )


async def test_enqueueing_again_for_the_same_run_changes_nothing_whatever_its_state(
    rig: Rig,
) -> None:
    rig.add("a")
    await sync(rig)
    [run] = await run_ids(rig)
    first = await rig.rows("SELECT * FROM jobs ORDER BY kind")
    await enqueue_again(rig, run)
    assert await rig.rows("SELECT * FROM jobs ORDER BY kind") == first
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        job = await jobs.lease(conn, "w", ["extract"], 60, clock=rig.clock)
        assert job is not None
        await jobs.complete(conn, job, clock=rig.clock)
    done = await rig.rows("SELECT * FROM jobs ORDER BY kind")
    await enqueue_again(rig, run)
    assert await rig.rows("SELECT * FROM jobs ORDER BY kind") == done
    assert [t[3] for t in await triggers(rig)] == ["succeeded", "queued"]


async def test_two_runs_of_one_source_get_separate_jobs(rig: Rig) -> None:
    rig.add("a")
    await sync(rig)
    await sync(rig)
    runs = await run_ids(rig, "succeeded")
    assert len(runs) == 2
    assert len({t[1] for t in await triggers(rig)}) == 4


async def test_a_reconcile_retried_after_its_run_finished_adds_no_trigger(rig: Rig) -> None:
    rig.add("a")
    await reconcile_run(rig, "reconcile:one")
    first = await rig.rows("SELECT * FROM jobs ORDER BY kind")
    await reconcile_run(rig, "reconcile:one")  # the same job key reuses its run row
    assert len(await run_ids(rig)) == 1
    assert await rig.rows("SELECT * FROM jobs ORDER BY kind") == first


async def test_the_key_is_the_kind_and_the_canonical_run_id() -> None:
    run = uuid4()
    assert pipeline_trigger.trigger_key("extract", run) == f"pipeline:extract:{run}"
    assert str(run) == str(run).lower()


# ---- criterion 7: no trigger without a succeeded run ------------------------------------------


async def test_a_run_that_fails_in_a_later_batch_enqueues_nothing(engine_url: str) -> None:
    async with make_rig(engine_url, page_size=2) as paged:
        for index in range(5):
            paged.add(f"i{index}")
        calls = 0

        async def second_batch_fails(*_: Any) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise SourceFault

        paged.connector.hooks["changes"] = second_batch_fails
        with pytest.raises(ConnectorError):
            await sync(paged)
        assert await paged.checkpoint() == "2"  # the first batch committed
        assert [r[1] for r in await paged.runs()] == ["failed"]
        assert await triggers(paged) == []


async def test_a_batch_that_is_too_large_enqueues_nothing(engine_url: str) -> None:
    async with make_rig(engine_url, sync_batch_size=1) as small:
        small.add("a")
        small.add("b")
        with pytest.raises(BatchTooLarge):
            await sync(small)
        [(status, counts)] = [(r[1], r[2]) for r in await small.runs()]
        assert (status, counts["error_class"]) == ("failed", "BatchTooLarge")
        assert await triggers(small) == []


async def test_a_reconcile_write_that_raises_enqueues_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("a")

    async def boom(*_: Any, **__: Any) -> None:
        raise Injected

    monkeypatch.setattr(reconcile, "write_unit", boom)
    with pytest.raises(Injected):
        await reconcile_run(rig)
    assert [r[1] for r in await rig.runs()] == ["failed"]
    assert await triggers(rig) == []
    assert reconcile_write.write_unit is not boom


@pytest.mark.parametrize("runner", ["sync", "reconcile"])
async def test_a_fault_while_enqueueing_commits_nothing_and_fails_the_run(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, runner: str
) -> None:
    """The fault comes after the first kind was enqueued: neither the trigger nor the succeeded
    status commits, the run is recorded ``failed`` with the class name, and the error is raised
    again (so the job fails and is retried)."""
    rig.add("a")
    real = jobs.enqueue
    calls = 0

    async def second_fails(*args: Any, **kwargs: Any) -> UUID:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Injected
        return await real(*args, **kwargs)

    monkeypatch.setattr(jobs, "enqueue", second_fails)
    run = sync if runner == "sync" else reconcile_run
    with pytest.raises(Injected):
        await run(rig)
    assert calls == 2
    assert await triggers(rig) == []
    [(status, counts)] = [(r[1], r[2]) for r in await rig.runs()]
    assert (status, counts["error_class"]) == ("failed", "Injected")


async def test_a_fault_while_enqueueing_leaves_a_run_that_is_never_succeeded_without_triggers(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fault comes after the first kind and the write of the ``failed`` status fails too:
    the run is then still ``running`` with no trigger, never ``succeeded`` without its triggers
    (mutation: enqueue in a transaction of its own after ``runs.finish``)."""
    from brain.core.catalog import runs

    rig.add("a")
    real_enqueue, real_finish = jobs.enqueue, runs.finish
    calls = 0

    async def second_fails(*args: Any, **kwargs: Any) -> UUID:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Injected
        return await real_enqueue(*args, **kwargs)

    async def finish(conn: Any, run_id: UUID, status: str, *args: Any, **kw: Any) -> bool:
        if status == "failed":
            raise SourceFault
        return await real_finish(conn, run_id, status, *args, **kw)

    monkeypatch.setattr(jobs, "enqueue", second_fails)
    monkeypatch.setattr(runs, "finish", finish)
    with pytest.raises(Injected):
        await sync(rig)
    assert await triggers(rig) == []
    assert [r[1] for r in await rig.runs()] == ["running"]


async def test_a_failure_to_record_the_failed_run_keeps_the_original_error(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.core.catalog import runs

    rig.add("a")

    async def always(*_: Any, **__: Any) -> bool:
        raise Injected

    monkeypatch.setattr(runs, "finish", always)
    with pytest.raises(Injected):
        await sync(rig)
    assert await triggers(rig) == []


# ---- criterion 12: the payload parser ---------------------------------------------------------

SOURCE = "0f9f0b8e-4d0a-4c5e-9e0a-0a5d4f6d3b11"
RUN = "7a1c2b3d-0e4f-4a5b-8c6d-9e0f1a2b3c4d"


def job_with(payload: Any) -> Job:
    return dataclasses.replace(make_job("extract", uuid4()), payload=payload)


async def test_the_accepted_payload() -> None:
    found = pipeline_trigger.trigger_payload(job_with({"source_id": SOURCE, "run_id": RUN}))
    assert (found.source_id, found.run_id) == (UUID(SOURCE), UUID(RUN))
    with pytest.raises(AttributeError):
        found.source_id = uuid4()  # type: ignore[misc]


class Text(str):
    pass


CANARY = "LEAK-CANARY-TEXT"
REFUSED: list[Any] = [
    {},
    {"source_id": SOURCE},
    {"run_id": RUN},
    {"source_id": SOURCE, "run_id": RUN, "extra": CANARY},
    {"source_id": SOURCE.upper(), "run_id": RUN},
    {"source_id": SOURCE, "run_id": RUN.upper()},
    {"source_id": "{" + SOURCE + "}", "run_id": RUN},
    {"source_id": SOURCE.replace("-", ""), "run_id": RUN},
    {"source_id": "urn:uuid:" + SOURCE, "run_id": RUN},
    {"source_id": 5, "run_id": RUN},
    {"source_id": SOURCE, "run_id": None},
    {"source_id": Text(SOURCE), "run_id": RUN},
    {"source_id": SOURCE, "run_id": Text(RUN)},
    {"source_id": CANARY, "run_id": RUN},
    {"source_id": SOURCE, "run_id": CANARY},
    [SOURCE, RUN],
    None,
    "text",
]


@pytest.mark.parametrize("payload", REFUSED)
async def test_every_other_payload_is_refused_with_fixed_text(payload: Any) -> None:
    with pytest.raises(InvalidJob) as caught:
        pipeline_trigger.trigger_payload(job_with(payload))
    assert CANARY not in str(caught.value)
    assert SOURCE not in str(caught.value)
    assert RUN not in str(caught.value)
