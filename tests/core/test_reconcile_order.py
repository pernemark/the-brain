"""In which order a reconcile reads, and when a limit no longer fails it (``docs/work/M05-22.md``
decisions 1 to 3, criteria 1 to 5).

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and store;
see ``limit_support`` for the fixtures. Synthetic data only. Visibility is asked of
``brain.permissions``. The mutation a test turns red on is in its docstring.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core import reconcile
from brain.core.catalog.evidence import CurrentEvidence
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import (
    ConnectorError,
    DiscoveredItem,
    ItemRef,
    PermissionUnknown,
    RateLimited,
)
from brain.core.reconcile_order_calc import in_order
from tests.core.coverage_support import state_of
from tests.core.engine_support import make_job, reconcile_between
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    RETRY_AFTER,
    SourceLimit,
    batch,
    batch_size,
    change,
    last_run,
    limited_sync,
    pass_note,
    refused,
    run_sync,
)
from tests.core.retired_support import HoldRig, hold_rig
from tests.core.test_reconcile_hidden import CHECKED

pytestmark = pytest.mark.anyio

ITEMS = [f"i{n}-LIVE-CANARY-{n}" for n in range(10)]
LAST = ITEMS[-1]
BUDGET = 4

# --- the pure function ----------------------------------------------------------------------------

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
JOB = NOW + timedelta(hours=1)


def asset(name: str, *, live: bool = True, **fields: Any) -> AssetState:
    values: dict[str, Any] = {
        "id": UUID(int=sum(name.encode())),
        "external_id": name,
        "deleted_at": None if live else NOW,
        "current_revision_id": uuid4(),
        "changes": 1,
        "revision_status": "fetched",
        "revision_source": "r1",
        "last_change": "added",
        "path": f"{name}.txt",
        "collection": None,
        "coverage": "indexed",
        "evidence": uuid4(),
    }
    return AssetState(**(values | fields))


def at(minutes: float, status: str = "known") -> CurrentEvidence:
    return CurrentEvidence(status, NOW + timedelta(minutes=minutes))


# name -> (asset, evidence); in the order of the listing. The job was made at minute 60.
TABLE: dict[str, tuple[AssetState | None, CurrentEvidence | None]] = {
    "covered, newer": (asset("covered, newer"), at(90)),
    "never held": (None, None),
    "known, new": (asset("known, new"), at(30)),
    "no evidence": (asset("no evidence", evidence=None), None),
    "covered, unknown": (asset("covered, unknown"), at(80, "unknown")),
    "error since the job": (asset("error since the job"), at(75, "error")),
    "unknown, old": (asset("unknown, old"), at(10, "unknown")),
    "deleted": (asset("deleted", live=False), at(1)),
    "equal, first": (asset("equal, first"), at(20)),
    "equal, second": (asset("equal, second"), at(20)),
    "to ingest since the job": (asset("to ingest since the job", revision_source="r0"), at(85)),
    "stale since the job": (asset("stale since the job", coverage="stale"), at(86)),
    "failed since the job": (asset("failed since the job", coverage="failed"), at(87)),
    "denied since the job": (asset("denied since the job", revision_status="denied"), at(87.5)),
    "moved since the job": (asset("moved since the job", path="old.txt"), at(88)),
    "error, oldest": (asset("error, oldest"), at(5, "error")),
    "a second before": (asset("a second before"), at(60 - 1 / 60)),
    "covered, as the job": (asset("covered, as the job"), at(60)),
}
EXPECTED = [
    "error, oldest",
    "unknown, old",
    "equal, first",
    "equal, second",
    "known, new",
    "a second before",
    "error since the job",
    "to ingest since the job",
    "stale since the job",
    "failed since the job",
    "denied since the job",
    "moved since the job",
    # no live asset, or none with evidence
    "never held",
    "no evidence",
    "deleted",
    # covered
    "covered, as the job",
    "covered, unknown",
    "covered, newer",
]


def test_the_order() -> None:
    """Mutations: the listing's order; the newest first; covered items not last; ``error``, an item
    to ingest or an unconfirmed one covered; the time of the job ignored."""
    listed = [DiscoveredItem(ItemRef(n, f"{n}.txt", "r1"), None, "available") for n in TABLE]
    held = {name: state for name, (state, _) in TABLE.items() if state is not None}
    assert len({state.id for state in held.values()}) == len(held)
    dated = {
        held[name].id: evidence for name, (_, evidence) in TABLE.items() if evidence is not None
    }
    order = in_order(listed, held, dated, JOB)
    assert [item.ref.external_id for item in order.items] == EXPECTED
    assert order.covered_from == EXPECTED.index("covered, as the job")
    assert in_order([], held, dated, JOB).items == []


# --- the rig --------------------------------------------------------------------------------------


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    """The rig with ten items alone, listed in the order of ``ITEMS``; ``g`` and ``h`` see them.
    Both are named, so a read of ``h`` alone only takes away and needs no question (M12-100)."""
    async with hold_rig(engine_url) as made:
        made.quietly(*(partial(made.rig.backend.remove, i) for i in list(made.rig.backend.items)))
        for item in ITEMS:
            made.add(item, "B", "g", "h")
        await made.rig.sync()
        made.forget_reads()
        yield made


@pytest.fixture
def limit(hold: HoldRig) -> SourceLimit:
    return SourceLimit(hold)


class Reconcile:
    """One reconcile job and its attempts. It is made at the time of the platform's clock."""

    def __init__(self, hold: HoldRig, limit: SourceLimit) -> None:
        self.hold, self.limit = hold, limit
        self.created_at = hold.rig.clock()
        self.job = dataclasses.replace(
            make_job("reconcile", hold.rig.source_id), created_at=self.created_at
        )
        self.attempts = 0

    async def attempt(
        self, budget: int | None = BUDGET, *at: tuple[str, str], fails: bool | None = None
    ) -> dict[str, Any]:
        """One attempt; the counts of its run. ``fails``: whether the limit fails it (None: when it
        is met)."""
        self.attempts += 1
        self.hold.forget_reads()
        self.limit.reset(*at, budget=budget)
        job = dataclasses.replace(self.job, attempts=self.attempts)
        call = reconcile.reconcile(self.hold.rig.env, job, after_run=("a-pipeline",))
        raised: RateLimited | None = None
        try:
            await call
        except RateLimited as error:
            raised = error
        status, counts = await last_run(self.hold)
        if fails is None:
            fails = self.limit.met is not None
        assert self.limit.late == []
        assert (raised is not None) is fails
        if raised is None:
            assert status == "succeeded"
        else:
            assert raised.retry_after == RETRY_AFTER
            assert (status, counts["error_class"]) == ("failed", "RateLimited")
        return counts

    def read(self) -> list[str]:
        """The items whose evidence the last attempt read, in order."""
        return [item for method, item in self.limit.answered if method == "permissions"]


async def jobs(hold: HoldRig) -> int:
    return int(await hold.rig.one("SELECT count(*) FROM jobs"))


async def ages(hold: HoldRig) -> dict[str, datetime]:
    return {item: (await hold.rig.evidence_rows(item))[-1][2] for item in ITEMS}


# --- criterion 1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("size", [1, 3, 100])
async def test_a_revocation_late_in_the_list_is_read(
    hold: HoldRig, limit: SourceLimit, size: int
) -> None:
    """Mutations: the listing's order; the newest first; covered items not last."""
    batch_size(hold, size)
    hold.rig.backend.items[LAST].principals = (hold.rig.principal("h"),)
    note = await pass_note(hold)
    job = Reconcile(hold, limit)
    counts = await job.attempt(fails=True)
    assert job.read() == ITEMS[:4]
    assert counts["left_out"] == 6
    assert await hold.seen_by(LAST) == ALL
    await job.attempt(fails=True)
    assert job.read() == ITEMS[4:8]
    assert await jobs(hold) == 0
    assert await pass_note(hold) == note
    before = await hold.contents(ITEMS)

    # criterion 3: every item was read for this job, so the limit no longer fails the run
    counts = await job.attempt(fails=False)
    assert job.read() == [*ITEMS[8:], *ITEMS[:2]]
    assert await hold.seen_by(LAST) == ONLY_H
    assert counts["kept"] == 6
    assert "left_out" not in counts
    assert "error_class" not in counts
    assert await pass_note(hold) != note
    assert await jobs(hold) == 1
    after = await hold.contents(ITEMS)
    assert after["assets"] != before["assets"]
    for item in ITEMS[2:8]:
        assert len(await hold.rig.evidence_rows(item)) == 2  # the sync's, and this job's
        assert await hold.seen_by(item) == ALL


async def test_the_next_job_starts_where_a_dead_one_ended(
    hold: HoldRig, limit: SourceLimit
) -> None:
    """Mutation: the listing's order."""
    hold.rig.backend.items[LAST].principals = (hold.rig.principal("h"),)
    await Reconcile(hold, limit).attempt(fails=True)
    second = Reconcile(hold, limit)
    await second.attempt(fails=True)
    assert second.read() == ITEMS[4:8]
    third = Reconcile(hold, limit)
    await third.attempt(fails=True)
    assert third.read() == [*ITEMS[8:], *ITEMS[:2]]
    assert await hold.seen_by(LAST) == ONLY_H


# --- criterion 2 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("size", [1, 3, 100])
async def test_the_order_of_the_reads_does_not_depend_on_the_slices(
    hold: HoldRig, limit: SourceLimit, size: int
) -> None:
    batch_size(hold, size)
    new, old = "new-LIVE-CANARY-20", ITEMS[0]
    listed = hold.rig.backend.items
    hold.quietly(partial(hold.add, new, "B", "g"))
    hold.rig.backend.items = {new: listed.pop(new), **listed}  # listed first
    hold.rig.backend.change(old, b"edited")
    await hold.rig.sync()  # the evidence of ``old`` is the newest now, and ``new`` is held
    hold.quietly(partial(hold.add, "newer-LIVE-CANARY-21", "B", "g"))
    job = Reconcile(hold, limit)
    await job.attempt(None)
    assert job.read()[:9] == ITEMS[1:]
    assert job.read()[-1] == "newer-LIVE-CANARY-21"
    assert set(job.read()[9:-1]) >= {old}


@pytest.mark.parametrize("error", [ConnectorError("no answer"), PermissionUnknown("unknown")])
async def test_an_item_whose_read_fails_holds_up_nobody(
    hold: HoldRig, limit: SourceLimit, error: Exception
) -> None:
    """Three items fail at each read; with a budget of four they would use up most of it. Mutation:
    items with ``error`` or ``unknown`` evidence always first."""
    failing = ITEMS[:3]
    job = Reconcile(hold, limit)
    hold.connector.fail_permissions.update(dict.fromkeys(failing, error))
    seen: set[str] = set()
    covers = isinstance(error, PermissionUnknown)
    for fails in (True, True, not covers):
        await job.attempt(fails=fails)
        seen |= set(job.read())
    assert seen == set(ITEMS)
    for item in failing:
        assert await hold.seen_by(item) == []
    if not covers:  # ``error`` is never covered: the three are read before the others
        await job.attempt(fails=False)
        assert sorted(job.read()[:3]) == failing


@pytest.mark.parametrize("place", [0, 9])
async def test_an_item_of_a_retired_collection_is_hidden_after_the_first_attempt(
    hold: HoldRig, limit: SourceLimit, place: int
) -> None:
    """Mutation: the retired check left out after the limit."""
    moved = ITEMS[place]
    await hold.retire("A")
    hold.relist(moved, "A")
    await Reconcile(hold, limit).attempt(2, fails=True)
    assert await hold.seen_by(moved) == []


# --- criterion 3 ----------------------------------------------------------------------------------


async def two_attempts(hold: HoldRig, limit: SourceLimit) -> Reconcile:
    """Eight of the ten items are read for the job; ``ITEMS[8:]`` are not."""
    job = Reconcile(hold, limit)
    await job.attempt(fails=True)
    await job.attempt(fails=True)
    return job


async def test_the_items_not_read_again_are_untouched(hold: HoldRig, limit: SourceLimit) -> None:
    job = await two_attempts(hold, limit)
    kept = ITEMS[2:8]
    before = await hold.contents(kept)
    assert (await job.attempt(fails=False))["kept"] == len(kept)
    assert await hold.contents(kept) == before


async def test_a_covered_item_is_read_again_within_the_budget(
    hold: HoldRig, limit: SourceLimit
) -> None:
    """Mutation: covered items skipped."""
    job = await two_attempts(hold, limit)
    revoked = ITEMS[1]
    hold.rig.backend.items[revoked].principals = (hold.rig.principal("h"),)
    await job.attempt(fails=False)
    assert await hold.seen_by(revoked) == ONLY_H


async def test_nothing_is_kept_when_the_budget_reaches_everything(
    hold: HoldRig, limit: SourceLimit
) -> None:
    job = await two_attempts(hold, limit)
    counts = await job.attempt(None, fails=False)
    assert job.read() == [*ITEMS[8:], *ITEMS[:8]]
    assert "kept" not in counts


async def hidden_by_a_sync(hold: HoldRig, item: str) -> None:
    """A sync that meets the limit hides ``item``: an entry it left out is behind a refused one."""
    limit = SourceLimit(hold)
    limit.reset(("fetch", item))
    entries = (change(hold, item, "k1"), refused(change(hold, item, "k2")))
    await limited_sync(hold, batch(*entries))
    hold.connector.hooks.clear()
    assert (await hold.rig.current_evidence(item))[0] == "error"


NOT_COVERED = ("revision", "path", "collection", "error", "stale", "failed", "denied")


@pytest.mark.parametrize("why", NOT_COVERED)
async def test_a_limit_at_an_item_that_is_not_covered_fails_the_run(
    hold: HoldRig, limit: SourceLimit, why: str
) -> None:
    """Mutations: an item to ingest, an unconfirmed one, or one with ``error`` covered."""
    job = await two_attempts(hold, limit)
    await job.attempt(2, ("permissions", ITEMS[0]), fails=False)  # all ten are covered
    item = ITEMS[5]
    hold.connector.hooks.clear()
    if why == "revision":
        hold.quietly(partial(hold.edit, item))
    elif why == "path":
        hold.quietly(partial(hold.rig.backend.rename, item, "docs/renamed.txt"))
    elif why == "collection":
        hold.rig.backend.collection("C", "Collection C")
        hold.relist(item, "C")
    elif why == "error":
        await hidden_by_a_sync(hold, item)
    else:
        await CHECKED[why](hold, item)
        assert (await state_of(hold.rig, item) or ("",))[0] == why
        # a denied item is seen by nobody (M12-100 amendment 1)
        evidence = "error" if why == "denied" else "known"
        assert (await hold.rig.current_evidence(item))[0] == evidence
    if why != "error":
        assert await hold.seen_by(item) == ([] if why == "denied" else ALL)
    limit = SourceLimit(hold)
    job.limit = limit
    note = await pass_note(hold)
    method = "permissions" if why == "error" else "fetch"
    counts = await job.attempt(None, (method, item), fails=True)
    assert limit.answered == []  # it is read first: every other item is covered
    assert counts["left_out"] == len(ITEMS)
    assert await pass_note(hold) == note


@pytest.mark.parametrize("read", ["a second before the job", "after the job, by a sync"])
async def test_what_the_time_of_the_job_decides(
    hold: HoldRig, limit: SourceLimit, read: str
) -> None:
    """Mutations: covered without the time, or by ``started_at``, which each attempt sets anew."""
    item = ITEMS[5]
    job = Reconcile(hold, limit)
    if read.startswith("after"):
        hold.connector.hooks.clear()
        await run_sync(hold, batch(change(hold, item, "k1")))
        limit = SourceLimit(hold)
        job.limit = limit
    else:
        hold.connector.read_at[item] = job.created_at - timedelta(seconds=1)
    await job.attempt(None, fails=False)
    # every item but ``item`` was read for the job by that attempt, ``item`` before or after it
    late = read.startswith("after")
    if late:
        assert job.read() == [*(i for i in ITEMS if i != item), item]
    counts = await job.attempt(None, ("permissions", item), fails=not late)
    assert (("kept" in counts), ("left_out" in counts)) == (late, not late)


# --- criterion 5 ----------------------------------------------------------------------------------


async def test_a_covered_item_hidden_during_the_reconcile_stays_hidden(
    hold: HoldRig, limit: SourceLimit
) -> None:
    """M05-21 decision 1 for a covered item, which the attempt reads again."""
    job = await two_attempts(hold, limit)
    item = ITEMS[0]
    hold.connector.hooks.clear()

    async def between() -> None:
        await hidden_by_a_sync(hold, item)
        assert await hold.seen_by(item) == []

    async def third(key: str | None = None) -> None:
        del key
        await reconcile.reconcile(hold.rig.env, dataclasses.replace(job.job, attempts=3))

    hold.rig.reconcile = third  # type: ignore[method-assign]
    await reconcile_between(hold.rig, "discovered", between)
    [(status, counts)] = [run[1:] for run in await hold.rig.runs() if run[0] == "reconcile"]
    assert (status, counts["left_hidden"]) == ("succeeded", 1)
    assert await hold.seen_by(item) == []
    assert await hold.seen_by(ITEMS[1]) == ALL
