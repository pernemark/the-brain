"""The matrix (M08-7 criteria 1 and 2): for each placement and condition, an answer is the same
with the hidden item in both engines as without it. SYNTHETIC DATA ONLY.

Three answers are compared, each with a new decision cache. ``before``: only the visible part
exists. ``control``: the hidden items are indexed and may be seen, and the answer shows them, so
they match. ``after``: each is hidden in the catalog, without another job, and the whole answer,
its order, ``more``, ``partial`` and ``fresh_until`` included, is ``before``. What both engines
were asked and said proves that they still hold every item.

What is not claimed: OpenSearch's scores use statistics that hidden documents are part of, so two
visible documents that match about as well can in principle change places. The visible documents
here differ clearly.
"""

from __future__ import annotations

import logging

import pytest

from tests.search.combined_support import Both
from tests.search.leak.canaries import WORD, everything, issued, leaks, problems
from tests.search.leak.oracle import Asked, by, variants
from tests.search.leak.world import CONDITIONS, GHOSTS, PLACEMENTS, D, LeakWorld, Placement, build

pytestmark = pytest.mark.anyio


def test_the_check_of_the_canaries_finds_each_breach() -> None:
    assert problems(["4711"]) != []
    assert problems(["0123456789abcdef"]) != []
    assert problems(["LeakQZ-one-000001-QZend"] * 2) == ["not unique"]
    assert problems(["LeakQZ-one-000001-QZend", "LeakQZ-one-000001-QZend-more"]) != []
    assert problems(["LeakQZ-zebra-000001-QZend"]) != []


async def controls(world: LeakWorld) -> None:
    """Each hidden item is found, with every canary an answer can show, while it may be seen."""
    runs = {"s": {}, "dave": {"who": D}, "wide": {}}
    for variant in variants(world.placement):
        for control, values in runs.items():
            items = [i for i in world.hidden if CONDITIONS[i.condition].control == control]
            sources = [*world.sources, *([world.outside] if control == "wide" else [])]
            asked = await by(world.both, variant, *sources, **values)
            shown = everything(asked.value)
            for item in items:
                case = f"{world.placement}, {variant}, {item.condition}"
                assert item.asset in asked.ids, case
                assert leaks(shown, item.shown) == item.shown, case


def check_opensearch(world: LeakWorld, asked: Asked, case: str) -> None:
    offered = asked.offered()
    for item in world.hidden:
        expected = CONDITIONS[item.condition].opensearch == "offered"
        assert (item.asset in offered) is expected, f"{case}, {item.condition}"
    for item in world.ghosts:
        if item.shard is None:
            expected = GHOSTS[item.condition] == "offered"
            assert (item.asset in offered) is expected, f"{case}, {item.condition}"
    hidden = {item.asset: item.condition for item in [*world.hidden, *world.ghosts]}
    assert [hidden[asset] for asset in asked.fetched() & hidden.keys()] == [], case
    received = b"\n".join(done.received for done in asked.opensearch.exchanges).decode()
    assert [world.marks()[mark] for mark in leaks(received, world.marks())] == [], case


def check_zoekt(world: LeakWorld, asked: Asked, case: str) -> None:
    listed, queries, offered = asked.listed(), asked.code_queries(), asked.code_offered()
    assert queries, case
    for item in [*world.hidden, *world.ghosts]:
        if item.shard is None:
            continue
        where = f"{case}, {item.condition}"
        name = item.shard.name
        known = CONDITIONS.get(item.condition)
        # The list names the repositories with a manifest only (M08-14 decision 4), so the shard
        # without one is never listed; that Zoekt serves it is checked by the caller.
        expected = "unlisted" if known is None else known.zoekt
        assert listed.get(name) == (None if expected == "unlisted" else {item.shard.snapshot}), (
            where
        )
        assert any(name in query for query in queries) is (expected == "offered"), where
        assert (name in offered) is (expected == "offered"), where
        assert not any(name in query for query in asked.line_queries()), where


@pytest.mark.parametrize("placement", PLACEMENTS)
async def test_a_hidden_item_changes_nothing(
    both: Both, caplog: pytest.LogCaptureFixture, placement: Placement
) -> None:
    world = await build(both, placement)
    before = {name: await by(both, name, *world.sources) for name in variants(placement)}
    for name, asked in before.items():
        expected = world.visible[::2] if "some usable" in name else world.visible
        assert asked.ids == expected, name
        assert asked.value.fresh_until is not None
    await world.add_hidden()
    assert problems(issued()) == []
    await controls(world)
    await world.hide()
    for item in world.ghosts:
        if item.shard is not None:  # the shard without a manifest: Zoekt does hold it
            served = await world.both.code.served(item.source)
            assert served[f"r{item.shard.repo}"] == {item.shard.snapshot}

    marks, ids = world.marks(), await world.hidden_ids()
    caplog.set_level(logging.DEBUG)
    for name, first in before.items():
        case = f"{placement}, {name}"
        caplog.clear()
        after = await by(both, name, *world.sources)
        logged = caplog.text + " ".join(str(record.__dict__) for record in caplog.records)
        assert "httpx" in {record.name for record in caplog.records}  # it is recorded at all
        assert WORD not in logged, case  # nor what the caller searches for
        found = leaks(everything(after.value) + logged, marks, ids)
        assert sorted({marks.get(one) or str(one) for one in found}) == [], case
        judged = {facts.asset.id for facts in after.judged}
        assert [ids[asset] for asset in judged & ids.keys()] == [], case
        if not name.startswith("code") and placement != "code":
            check_opensearch(world, after, case)
        if not name.startswith("documents") and placement != "page":
            check_zoekt(world, after, case)
        assert everything(after.value) == everything(first.value), case
        assert after.value == first.value, case
