"""A rate limit in the middle of a call for several items (``docs/work/M12-72.md`` decision 6,
criterion 7): what is written, what is not reached, and how the run ends.

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers; see ``limit_support`` and
``group_support`` for the fixtures. Synthetic data only. Visibility is asked of
``brain.permissions``. The mutation a test turns red on is in its docstring.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from datetime import datetime
from functools import partial
from typing import Any

import pytest

from brain.core.connector_api import EvidenceAnswer, EvidenceBatch, RateLimited
from tests.core.group_support import Grouped, connector_of
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    RETRY_AFTER,
    SourceLimit,
    batch_size,
    pass_note,
)
from tests.core.retired_support import HoldRig, hold_rig
from tests.core.test_reconcile_order import Reconcile, jobs

pytestmark = pytest.mark.anyio

ITEMS = [f"i{n}-LIVE-CANARY-{n}" for n in range(10)]
MANY = [f"m{n:03d}-LIVE-CANARY-{n}" for n in range(253)]


async def rig_with(hold: HoldRig, items: list[str], *groups: str) -> None:
    """The rig with ``items`` alone, each readable by ``groups``; the sync deletes what it had.

    The tests change rights by naming fewer: a read that names somebody new needs the question of
    M12-100, which a limit leaves open."""
    for item in list(hold.rig.backend.items):
        hold.rig.backend.delete(item)
    for item in items:
        hold.add(item, "B", *groups)
    await hold.rig.sync()
    connector_of(hold.rig).calls.clear()


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url, Grouped) as made:
        await rig_with(made, ITEMS, "g", "h")
        yield made


@pytest.fixture
def limit(hold: HoldRig) -> SourceLimit:
    return SourceLimit(hold)


async def by_age(hold: HoldRig) -> list[tuple[str, datetime]]:
    """The live items, the oldest evidence first."""
    rows = await hold.rig.rows(
        "SELECT a.external_id, e.read_at FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.source_id = %s AND a.deleted_at IS NULL ORDER BY e.read_at",
        hold.rig.source_id,
    )
    return [(row[0], row[1]) for row in rows]


async def job_after(hold: HoldRig, limit: SourceLimit, uncovered: int) -> Reconcile:
    """A job made just after the ``uncovered`` oldest items were read: the others are covered."""
    job = Reconcile(hold, limit)
    ages = await by_age(hold)
    if uncovered < len(ages):
        job.created_at = ages[uncovered][1]
        job.job = dataclasses.replace(job.job, created_at=job.created_at)
    connector_of(hold.rig).calls.clear()
    return job


# --- none, 1, 100, 249 and all of 250 -------------------------------------------------------------


@pytest.mark.parametrize("covered", [False, True], ids=["before covered_from", "behind it"])
async def test_the_answered_items_are_written_and_the_others_are_not_reached(
    engine_url: str, covered: bool
) -> None:
    """253 items: the group is the 250 oldest. In the first case the last three are covered: they
    are left out with the others, or, when all of the group were answered, kept. Mutations: an item
    without an answer written as ``unknown``; an answered one left out; the ending of the run set
    by the last item of the group, or item by item; no pass note when nothing was missed."""
    async with hold_rig(engine_url, Grouped) as hold:
        await rig_with(hold, MANY, "g", "x0", "x1", "x2", "x3", "x4")
        limit, connector = SourceLimit(hold), connector_of(hold.rig)
        for round_, answered in enumerate((0, 1, 100, 249, 250)):
            job = await job_after(hold, limit, 0 if covered else 250)
            order = [item for item, _ in await by_age(hold)]
            read, rest = order[:answered], order[answered:]
            fewer = ["g", *(f"x{n}" for n in range(round_, 4))]  # one name less each round
            to = [hold.rig.principal(group) for group in fewer]
            for item in read:
                hold.rig.backend.items[item].principals = tuple(to)
            untouched, note = await hold.contents(rest), await pass_note(hold)

            fine = covered or answered == 250  # then the first item without an answer is covered
            counts = await job.attempt(answered, fails=not fine)

            assert connector.calls[0] == ("group", *order[:250])
            assert len(connector.calls) == (1 if answered < 250 else 2)  # the limit is met there
            name, other = ("kept", "left_out") if fine else ("left_out", "kept")
            assert counts[name] == 253 - answered
            assert other not in counts
            assert await hold.contents(rest) == untouched
            for item in read[:2] + read[-2:]:
                assert await hold.rig.current_evidence(item) == ("known", sorted(to))
            now = [item for item, _ in await by_age(hold)]
            assert now == rest + read  # and so the next run begins with those left out
            assert (await pass_note(hold) != note) is fine


# --- the forms of a limit -------------------------------------------------------------------------


@pytest.mark.parametrize("form", ["bare", "a batch without an answer", "answers nobody asked for"])
async def test_a_limit_without_an_answer_is_a_bare_limit(
    hold: HoldRig, limit: SourceLimit, form: str
) -> None:
    if form == "bare":
        connector_of(hold.rig).fail_group = RateLimited(RETRY_AFTER)
    else:
        strangers = (
            [EvidenceAnswer("other", outcome="unknown")] if form.startswith("answers") else []
        )
        connector_of(hold.rig).edit_batch = lambda found: EvidenceBatch(
            strangers, RateLimited(RETRY_AFTER)
        )
    job = await job_after(hold, limit, 10)
    before = await hold.contents(ITEMS)
    counts = await job.attempt(None, fails=True)
    assert counts["left_out"] == 10
    assert connector_of(hold.rig).calls == [("group", *ITEMS)]
    assert await hold.contents(ITEMS) == before


async def test_what_is_answered_unknown_or_failed_beside_a_limit_is_written(
    hold: HoldRig, limit: SourceLimit
) -> None:
    given = [
        EvidenceAnswer(ITEMS[0], outcome="unknown"),
        EvidenceAnswer(ITEMS[1], outcome="failed"),
        EvidenceAnswer(ITEMS[5], outcome="gone"),
    ]
    connector_of(hold.rig).edit_batch = lambda found: EvidenceBatch(given, RateLimited(RETRY_AFTER))
    counts = await (await job_after(hold, limit, 10)).attempt(None, fails=True)
    assert counts["left_out"] == 7
    states = [(await hold.rig.current_evidence(item))[0] for item in ITEMS]
    expected = ["known"] * 10
    expected[0], expected[1], expected[5] = "unknown", "error", "error"
    assert states == expected
    assert not await hold.deleted(ITEMS[5])
    assert [await hold.seen_by(item) for item in ITEMS] == [
        ALL if state == "known" else [] for state in expected
    ]


async def test_the_first_item_without_an_answer_decides(hold: HoldRig, limit: SourceLimit) -> None:
    """The answers may leave out an item in the middle."""
    batch_size(hold, 4)
    connector = connector_of(hold.rig)
    connector.edit_batch = lambda found: EvidenceBatch(
        [a for a in found.answers if a.external_id != ITEMS[1]], RateLimited(RETRY_AFTER)
    )
    untouched = await hold.contents([ITEMS[1], *ITEMS[4:]])
    counts = await (await job_after(hold, limit, 4)).attempt(None, fails=True)
    assert counts["left_out"] == 7
    assert connector.calls == [("group", *ITEMS[:4])]
    assert await hold.contents([ITEMS[1], *ITEMS[4:]]) == untouched


# --- all answered, and a limit beside them --------------------------------------------------------


AFTER: dict[str, tuple[int, tuple[int, ...], str | None]] = {
    # the first covered place, the held places, how the rest is counted
    "one that is not covered": (6, (), "left_out"),
    "a covered one": (4, (), "kept"),
    "a held one, then one that is not covered": (6, (4,), "left_out"),
    "a held one, then a covered one": (5, (4,), "kept"),
    "held ones over two slices, then a covered one": (9, (4, 5, 6, 7, 8), "kept"),
    "held ones over two slices, then one that is not covered": (10, (4, 5, 6, 7, 8), "left_out"),
    "held ones alone": (10, (4, 5, 6, 7, 8, 9), None),
}


@pytest.mark.parametrize("what", AFTER)
async def test_when_all_were_answered_the_next_item_decides(
    hold: HoldRig, limit: SourceLimit, what: str
) -> None:
    """The first group is ``ITEMS[:4]``. A held item is in a retired collection. Mutations: the
    ending of the run set by the last item of the group; a run that raises, or that writes no pass
    note, when nothing was left."""
    covered_from, held, name = AFTER[what]
    batch_size(hold, 4)
    if held:
        for place in held:
            hold.rig.backend.items[ITEMS[place]].collection = "A"
            await hold.rig.rows(
                "UPDATE assets SET collection_id = %s WHERE source_id = %s AND external_id = %s",
                await hold.collection_id("A"),
                hold.rig.source_id,
                ITEMS[place],
            )
        await hold.rig.rows(
            "UPDATE coverage_items c SET collection_id = a.collection_id FROM assets a "
            "WHERE a.id = c.asset_id AND a.source_id = %s",
            hold.rig.source_id,
        )
        await hold.retire("A")
    hold.rig.backend.items[ITEMS[3]].principals = (hold.rig.principal("h"),)
    connector = connector_of(hold.rig)
    connector.edit_batch = lambda found: EvidenceBatch(found.answers, RateLimited(RETRY_AFTER))
    untouched, note = await hold.contents(ITEMS[4:]), await pass_note(hold)
    job = await job_after(hold, limit, covered_from)
    counts = await job.attempt(None, fails=name == "left_out")
    assert connector.calls == [("group", *ITEMS[:4])]  # nothing is read after the limit
    found = {key: counts[key] for key in ("left_out", "kept", "retired") if key in counts}
    expected: dict[str, Any] = {"retired": len(held)} if held else {}
    if name is not None:
        expected[name] = 6 - len(held)
    assert found == expected
    assert await hold.seen_by(ITEMS[3]) == ONLY_H
    assert await hold.contents(ITEMS[4:]) == untouched
    assert (await pass_note(hold) == note) is (name == "left_out")
    assert await jobs(hold) == (0 if name == "left_out" else 1)


async def test_the_next_item_may_be_a_covered_one_of_the_same_slice(
    hold: HoldRig, limit: SourceLimit
) -> None:
    """All ten items are in one slice, and the group ends at the first covered one. Mutation: the
    items not reached counted from the start of the slice."""
    connector = connector_of(hold.rig)
    connector.edit_batch = lambda found: EvidenceBatch(found.answers, RateLimited(RETRY_AFTER))
    untouched, note = await hold.contents(ITEMS[4:]), await pass_note(hold)
    counts = await (await job_after(hold, limit, 4)).attempt(None, fails=False)
    assert connector.calls == [("group", *ITEMS[:4])]
    assert counts["kept"] == 6
    assert "left_out" not in counts
    assert await hold.contents(ITEMS[4:]) == untouched
    assert await pass_note(hold) != note


@pytest.mark.parametrize("size", [10, 1000])
async def test_a_limit_beside_the_last_answers_leaves_nothing_undone(
    hold: HoldRig, limit: SourceLimit, size: int
) -> None:
    batch_size(hold, size)
    connector_of(hold.rig).edit_batch = lambda found: EvidenceBatch(
        found.answers, RateLimited(RETRY_AFTER)
    )
    note = await pass_note(hold)
    counts = await (await job_after(hold, limit, 10)).attempt(None, fails=False)
    assert not {"left_out", "kept", "error_class"} & set(counts)
    assert await pass_note(hold) != note


async def test_an_item_that_would_be_fetched_is_the_next_one_too(
    hold: HoldRig, limit: SourceLimit
) -> None:
    hold.quietly(partial(hold.edit, ITEMS[4]))
    connector_of(hold.rig).edit_batch = lambda found: EvidenceBatch(
        found.answers, RateLimited(RETRY_AFTER)
    )
    counts = await (await job_after(hold, limit, 4)).attempt(None, fails=True)
    # ``ITEMS[4]`` has a new revision, so it is not covered, whatever its age
    assert connector_of(hold.rig).calls == [("group", *ITEMS[:4])]
    assert counts["left_out"] == 6
    assert limit.late == []
