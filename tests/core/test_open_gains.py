"""A reconcile does not succeed while a gain that it read is left open by a limit
(``docs/work/M12-127.md``).

SYNTHETIC FIXTURES: real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, on the rig
of ``test_group_size``: the fake connector with ``still_gives`` and with ``permissions_of`` too, and
a window of requests for each attempt. A job is made before its first read, so what an earlier
attempt of it read is covered. Visibility is asked of ``brain.permissions``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core import ingest, reconcile
from brain.core.connector_api import EvidenceBatch, RateLimited
from brain.core.job_types import Job
from tests.core.confirm_support import Calling, Grouping, open_to
from tests.core.engine_support import Rig, make_job, make_rig
from tests.core.group_support import connector_of
from tests.core.test_group_size import Source, job, seen_by, stored

pytestmark = pytest.mark.anyio


@pytest.fixture(params=[Calling, Grouping], ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param, page_size=1000) as made:
        yield made


@pytest.fixture
async def calling(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=Calling, page_size=1000) as made:
        yield made


@pytest.fixture
async def grouping(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=Grouping, page_size=1000) as made:
        yield made


def a_job(rig: Rig) -> Job:
    return dataclasses.replace(make_job("reconcile", rig.source_id), created_at=rig.clock())


async def last_counts(rig: Rig) -> tuple[str, dict[str, Any]]:
    _, status, counts = (await rig.runs())[-1]
    return status, counts


# --- criteria 1 and 5 -----------------------------------------------------------------------------


async def test_one_job_writes_all_gains(rig: Rig) -> None:
    """Red before: attempt 2 met the limit at a covered item and succeeded with 36 of 60 gains.
    Each attempt that meets the limit makes the whole window of requests, as before. Mutation: an
    open question of a covered item counted ``kept``."""
    names = await stored(rig, 60, "g", "x")
    for name in names:
        open_to(rig, name, "g", "h")
    spent = await job(rig, "reconcile", Source(rig), 90)
    assert spent[:-1] == [90] * (len(spent) - 1)
    assert 2 < len(spent) <= 5
    assert await seen_by(rig, names) == names
    assert await seen_by(rig, names, "x") == []
    assert (await last_counts(rig))[0] == "succeeded"


# --- criterion 2 ----------------------------------------------------------------------------------


async def test_a_window_that_reaches_no_question_ends_with_the_limit(rig: Rig) -> None:
    names = await stored(rig, 2, "g", "x")
    for name in names:
        open_to(rig, name, "g", "h")
    source = Source(rig)
    made = a_job(rig)
    for attempt in range(1, 6):
        source.left = 2
        with pytest.raises(RateLimited):
            await reconcile.reconcile(rig.env, dataclasses.replace(made, attempts=attempt))
        status, counts = await last_counts(rig)
        assert (status, counts["error_class"]) == ("failed", "RateLimited")
        assert counts["left_open"] >= 1
        assert await seen_by(rig, names) == []
        assert await seen_by(rig, names, "x") == []  # written in the first
    assert source.counts["gives"] == 0


# --- criterion 3 ----------------------------------------------------------------------------------


async def test_covered_items_without_a_gain_are_kept(rig: Rig) -> None:
    """Mutation: every covered item at a limit ``left_out``."""
    made = a_job(rig)
    await stored(rig, 6)
    source = Source(rig)
    source.left = 2
    await reconcile.reconcile(rig.env, made)
    status, counts = await last_counts(rig)
    assert (status, counts["kept"]) == ("succeeded", 4)
    assert not {"left_out", "left_open"} & set(counts)


# --- criterion 4 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("unread", [0, 2], ids=["unread first", "unread last"])
async def test_an_open_gain_decides_over_an_unread_item_of_its_group(
    grouping: Rig, unread: int
) -> None:
    """``i0001`` gains, and one of the others gets no answer. Mutation: the first one found
    decides."""
    made = a_job(grouping)
    names = await stored(grouping, 3)
    open_to(grouping, names[1], "g", "h")
    connector_of(grouping).edit_batch = lambda found: EvidenceBatch(
        [a for a in found.answers if a.external_id != names[unread]], RateLimited(1)
    )
    with pytest.raises(RateLimited):
        await reconcile.reconcile(grouping.env, made)
    status, counts = await last_counts(grouping)
    assert status == "failed"
    assert (counts["kept"], counts["left_out"], counts["left_open"]) == (1, 1, 1)


async def test_an_open_gain_found_before_the_unread_item(calling: Rig) -> None:
    """The limit at the read of the item after the gain: the gain's question is found open first."""
    made = a_job(calling)
    names = await stored(calling, 2)
    open_to(calling, names[0], "g", "h")

    async def read(external_id: str) -> None:
        if external_id == names[1]:
            raise RateLimited(1)

    calling.connector.hooks["permissions"] = read
    with pytest.raises(RateLimited):
        await reconcile.reconcile(calling.env, made)
    status, counts = await last_counts(calling)
    assert status == "failed"
    assert (counts["kept"], counts["left_out"], counts["left_open"]) == (1, 1, 1)


# --- criterion 6 ----------------------------------------------------------------------------------


async def test_a_sync_leaves_out_an_entry_whose_question_met_the_limit(rig: Rig) -> None:
    """The branch "no answer because of the limit" of ``ingest_item``: without it the entry is
    written as one that got its answer. Nothing of it is, and it is counted ``left_out``."""
    names = await stored(rig, 2)
    for name in names:
        rig.backend.change(name, b"new " + name.encode())
        open_to(rig, name, "g", "h")
    before = [(await rig.current_revision(name), await rig.changes(name)) for name in names]

    async def limited(*_: Any) -> None:
        raise RateLimited(1)

    rig.connector.hooks["gives"] = limited
    with pytest.raises(RateLimited):
        await ingest.sync(rig.env, make_job("sync", rig.source_id))
    status, counts = await last_counts(rig)
    assert (status, counts["left_out"]) == ("failed", 2)
    assert not {"held_back", "left_open"} & set(counts)
    assert [(await rig.current_revision(n), await rig.changes(n)) for n in names] == before
    rig.connector.hooks.clear()
    await rig.sync()
    assert await seen_by(rig, names) == names
