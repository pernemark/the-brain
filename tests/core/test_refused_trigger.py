"""The one failed run that queues the pipeline: the last attempt of a job that leaves an item
without its new content (``docs/work/M12-95.md`` decision 4 and criterion 4).

Real PostgreSQL through the real ``sync`` and ``reconcile``; the fake connector and store; no worker
runs what is queued. The fixture checks after every test that no other failed run queued
anything (``pipeline_support``). Synthetic data only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest

from brain.core import jobs, pipeline_trigger
from brain.core.connector_api import ConnectorError, RateLimited
from brain.core.content_store import ContentStoreUnavailable
from tests.core import pipeline_support as ps
from tests.core.limit_support import SourceLimit, is_current
from tests.core.pipeline_support import KINDS, run_ids, triggers
from tests.core.retired_support import B1, B2, LOOSE, HoldRig, hold_rig
from tests.core.store_refusal_support import HANDLERS, Refusing, Tries, queued
from tests.core.test_reconcile_unconfirmed import make_stale

pytestmark = pytest.mark.anyio

LAST = 5


class Injected(Exception):
    pass


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made
        await ps.check_failed(made.rig)


@pytest.fixture
def store(hold: HoldRig) -> Refusing:
    return Refusing(hold.rig.store)


@pytest.fixture(params=HANDLERS)
def tries(hold: HoldRig, request: pytest.FixtureRequest) -> Tries:
    return Tries(hold, request.param)


async def test_only_the_last_attempt_queues_each_kind_once(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """Mutations: nothing queued by the last attempt; something by an earlier one."""
    hold.edit(B1)
    hold.edit(B2)
    store.contents = {hold.rig.backend.items[B1].content}
    for _ in range(LAST - 1):
        await tries.fails()
        assert await triggers(hold.rig) == []
    await tries.fails()
    assert await is_current(hold, B2)
    run = (await run_ids(hold.rig, "failed"))[-1]
    assert [(t[0], t[1], t[2], t[3]) for t in await triggers(hold.rig)] == [
        (
            kind,
            f"pipeline:{kind}:{run}",
            {"source_id": str(hold.rig.source_id), "run_id": str(run)},
            "queued",
        )
        for kind in KINDS
    ]


async def test_the_next_job_queues_its_own(hold: HoldRig, store: Refusing, tries: Tries) -> None:
    hold.edit(B1)
    store.everything = True
    await tries.fails(number=LAST)
    store.accept()
    await Tries(hold, tries.job.kind).succeeds()
    assert await queued(hold) == ["extract", "extract", "notify", "notify"]


async def test_a_last_attempt_that_a_limit_ends_as_well_queues_them(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """Refused, and then limited at the read of the same item's permissions."""
    hold.edit(B1)
    store.everything = True
    SourceLimit(hold).reset(("permissions", B1))
    counts = await tries.fails(RateLimited, number=LAST)
    assert (counts["not_stored"], counts["left_out"] > 0) == (1, True)
    assert await queued(hold) == list(KINDS)


async def test_a_last_attempt_that_only_a_limit_ends_queues_nothing(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    hold.edit(B1)
    SourceLimit(hold).reset(("fetch", B1))
    await tries.fails(RateLimited, number=LAST)
    assert await queued(hold) == []


@pytest.mark.parametrize("error", [ConnectorError, OSError])
async def test_a_last_attempt_that_fails_for_another_reason_queues_nothing(
    hold: HoldRig, store: Refusing, tries: Tries, error: type[Exception]
) -> None:
    async def broken(_: str) -> None:
        raise error("no")

    hold.edit(B1)
    if error is ConnectorError:
        hold.connector.hooks["changes" if tries.job.kind == "sync" else "discover"] = broken
    else:
        store.everything, store.error = True, error
    await tries.fails(error, number=LAST)
    assert await queued(hold) == []


Take = Callable[[HoldRig], Awaitable[Any]]
TAKEN: dict[str, Take] = {
    "swept": lambda hold: hold.rig.rows(
        "UPDATE sync_runs SET status = 'failed', finished_at = now() WHERE status = 'running'"
    ),
    "a later attempt": lambda hold: hold.rig.rows(
        "UPDATE sync_runs SET job_attempt = job_attempt + 1 WHERE status = 'running'"
    ),
}


@pytest.mark.parametrize("by", TAKEN)
async def test_a_last_attempt_that_has_lost_the_run_queues_nothing(
    hold: HoldRig, store: Refusing, tries: Tries, by: str
) -> None:
    """The store's error is raised all the same. Mutation: queued without asking who owns it."""
    hold.edit(B1)
    store.everything = True

    async def lose(_: str) -> None:
        await TAKEN[by](hold)

    hold.connector.hooks["permissions"] = lose
    with pytest.raises(ContentStoreUnavailable):
        await tries.attempt(LAST)
    assert await queued(hold) == []


async def test_a_last_attempt_with_only_items_checked_again_succeeds_and_queues(
    hold: HoldRig, store: Refusing
) -> None:
    await make_stale(hold, B1)
    store.everything = True
    tries = Tries(hold, "reconcile")
    await tries.attempt(LAST)
    assert (await tries.last_run())[0] == "succeeded"
    assert await queued(hold) == list(KINDS)


async def test_a_fault_while_queueing_leaves_the_run_failed_and_nothing_queued(
    hold: HoldRig, store: Refusing, tries: Tries, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first kind was queued before the fault: neither or both."""
    real, calls = jobs.enqueue, 0

    async def second_fails(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Injected
        return await real(*args, **kwargs)

    monkeypatch.setattr(jobs, "enqueue", second_fails)
    hold.edit(B1)
    hold.edit(LOOSE)
    store.contents = {hold.rig.backend.items[B1].content}
    counts = await tries.fails(number=LAST)
    assert calls == 2
    assert counts["not_stored"] == 1
    assert await queued(hold) == []


async def test_the_run_and_its_jobs_commit_together(
    hold: HoldRig, store: Refusing, tries: Tries, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the jobs are queued nobody else sees the run as failed. Mutation: queued in a
    transaction of its own."""
    seen: list[str] = []
    real = pipeline_trigger.enqueue_after_run

    async def looks(*args: Any, **kwargs: Any) -> None:
        await real(*args, **kwargs)
        seen.append((await hold.rig.runs())[-1][1])
        assert await queued(hold) == []

    monkeypatch.setattr(pipeline_trigger, "enqueue_after_run", looks)
    hold.edit(B1)
    store.everything = True
    await tries.fails(number=LAST)
    assert seen == ["running"]
    assert await queued(hold) == list(KINDS)
