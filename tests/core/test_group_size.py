"""Fewer items wait for one question in the later attempts of a job (``docs/work/M12-116.md``).

SYNTHETIC FIXTURES: real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, with the
fake connector with ``still_gives`` and with ``permissions_of`` too. A source takes ``window``
requests in an attempt and then answers with its rate limit: one for each ``fetch``, each item's
permissions and each question. Visibility is asked of ``brain.permissions``.
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core import ingest, reconcile
from brain.core.connector_api import RateLimited
from brain.core.group_size_calc import MOST, GroupSize
from tests.core.confirm_support import Calling, Grouping, open_to, text_of
from tests.core.engine_support import Rig, make_job, make_rig

pytestmark = pytest.mark.anyio

HANDLERS = ["sync", "reconcile"]
ATTEMPTS = range(1, 6)


@pytest.fixture(params=[Calling, Grouping], ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param, page_size=1000) as made:
        yield made


class Source:
    """The requests of one attempt, and what was asked."""

    def __init__(self, rig: Rig) -> None:
        self.left: int | None = None
        self.counts = {"fetch": 0, "permissions": 0, "gives": 0}
        self.gives: list[int] = []
        connector = rig.connector
        assert isinstance(connector, Calling)

        def hook(kind: str) -> Any:
            async def call(*_: Any) -> None:
                if self.left == 0:
                    raise RateLimited(1)
                if self.left is not None:
                    self.left -= 1
                self.counts[kind] += 1
                if kind == "gives":
                    self.gives.append(len(connector.asked[-1]))

            return call

        for kind in self.counts:
            connector.hooks[kind] = hook(kind)


async def stored(rig: Rig, count: int, *groups: str) -> list[str]:
    names = [f"i{n:04d}" for n in range(count)]
    for name in names:
        rig.add(name, b"old " + name.encode(), *(groups or ("g",)))
    await rig.sync()
    return names


def opened(rig: Rig, handler: str, names: list[str]) -> None:
    """Let ``h`` in; for a sync the content changes too, so that each item is fetched."""
    for name in names:
        if handler == "sync":
            rig.backend.change(name, b"new " + name.encode())
        open_to(rig, name, "g", "h")


async def seen_by(rig: Rig, names: list[str], group: str = "h") -> list[str]:
    return [name for name in names if await rig.sees(name, group)]


async def job(rig: Rig, handler: str, source: Source, window: int) -> list[int]:
    """The attempts of one job, each with a new window, up to one that meets no limit. Returns
    for each attempt how many requests it made; the last one raised unless the job succeeded."""
    made = make_job(handler, rig.source_id)
    made = dataclasses.replace(made, created_at=rig.clock())
    run = rig_run(handler)
    spent: list[int] = []
    for attempt in ATTEMPTS:
        source.left = window
        try:
            await run(rig.env, dataclasses.replace(made, attempts=attempt))
        except RateLimited:
            spent.append(window - source.left)
            if attempt == ATTEMPTS[-1]:
                raise
            continue
        spent.append(window - source.left)
        break
    return spent


def rig_run(handler: str) -> Any:
    return ingest.sync if handler == "sync" else reconcile.reconcile


def test_the_sizes() -> None:
    assert [GroupSize(attempt).size for attempt in range(1, 8)] == [50, 12, 3, 1, 1, 1, 1]
    size = GroupSize(4)
    grown = []
    for _ in range(7):
        size.written()
        grown.append(size.size)
    assert grown == [2, 4, 8, 16, 32, MOST, MOST]


# --- criterion 1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_window_too_small_for_fifty_items_ends_the_job(rig: Rig, handler: str) -> None:
    """Red on main, where each attempt asks for 50 and nothing is written. Mutations: the size
    always 50; the permissions still read for 50."""
    names = await stored(rig, 60)
    opened(rig, handler, names)
    window = 90 if handler == "reconcile" else 130  # 50 items and their question need more
    spent = await job(rig, handler, Source(rig), window)
    assert len(spent) > 1  # the first attempt wrote nothing
    assert await seen_by(rig, names) == names
    if handler == "sync":
        for name in names:
            assert await text_of(rig, name) == rig.backend.items[name].content


# --- criterion 2 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_window_for_one_item_writes_at_least_one_in_each_job(
    rig: Rig, handler: str
) -> None:
    """One item and its question: two reads and the question, in a sync its ``fetch`` too."""
    names = await stored(rig, 6)
    opened(rig, handler, names)
    source = Source(rig)
    window = 3 if handler == "reconcile" else 4
    done = 0
    for _ in range(len(names)):  # so many jobs end the work at the latest
        with contextlib.suppress(RateLimited):
            await job(rig, handler, source, window)
        now = len(await seen_by(rig, names))
        assert now > done or now == len(names)
        done = now
    assert done == len(names)


# --- criterion 3 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_window_for_less_than_one_item(rig: Rig, handler: str) -> None:
    """The limit is the job's error; a withdrawal is written, nobody gains anything."""
    withdrawn, opening = await stored(rig, 2, "g", "x")
    open_to(rig, withdrawn, "g")  # its events come first: a sync reads it before the limit
    if handler == "sync":
        rig.backend.change(withdrawn, b"new")
    opened(rig, handler, [opening])
    open_to(rig, opening, "g", "x", "h")
    source = Source(rig)
    window = 2 if handler == "reconcile" else 3
    for _ in range(2):
        with pytest.raises(RateLimited):
            await job(rig, handler, source, window)
        assert await seen_by(rig, [opening, withdrawn], "h") == []
        assert await seen_by(rig, [opening, withdrawn], "x") == [opening]
        assert await seen_by(rig, [opening, withdrawn], "g") == [opening, withdrawn]


# --- criterion 4 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("point", ["first read", "second read", "question"])
@pytest.mark.parametrize("attempt", [1, 2, 3, 4])
@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_limit_in_a_group(rig: Rig, handler: str, attempt: int, point: str) -> None:
    """The limit at the first read, the second read or the question of the group that holds
    ``i0005``. Mutation: an item written whose question was not asked."""
    names = await stored(rig, 16, "g", "x")
    opened(rig, handler, names)  # opened to h, x taken out
    met = names[5]
    reads = {met: 0}
    connector = rig.connector
    assert isinstance(connector, Calling)

    async def read(external_id: str) -> None:
        if external_id != met:
            return
        reads[met] += 1
        if reads[met] == {"first read": 1, "second read": 2}.get(point):
            raise RateLimited(1)

    async def asked(*_: Any) -> None:
        if point == "question" and met in connector.asked[-1]:
            raise RateLimited(1)

    connector.hooks["permissions"] = read
    connector.hooks["gives"] = asked
    made = dataclasses.replace(make_job(handler, rig.source_id), created_at=rig.clock())
    run = rig_run(handler)
    with pytest.raises(RateLimited):
        await run(rig.env, dataclasses.replace(made, attempts=attempt))
    gained = await seen_by(rig, names)
    asked_and_given = [name for call in connector.asked for name in call if met not in call]
    assert gained == sorted(asked_and_given)  # nobody gains anything from the group of the limit
    assert met not in gained
    for name in gained:
        assert not await rig.sees(name, "x")
    assert not await rig.sees(met, "x") or point == "first read"  # read once: taken away
    connector.hooks.clear()
    await run(rig.env, dataclasses.replace(made, attempts=attempt + 1))
    assert await seen_by(rig, names) == names
    assert await seen_by(rig, names, "x") == []


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_thousand_items_without_a_limit(rig: Rig, handler: str) -> None:
    """The requests of the first attempt are those of before this item: questions for 50, and
    with ``permissions_of`` the reads in as many calls as before."""
    names = await stored(rig, 1000)
    opened(rig, handler, names)
    source = Source(rig)
    assert isinstance(rig.connector, Calling)
    rig.connector.asked.clear()
    if isinstance(rig.connector, Grouping):
        rig.connector.calls.clear()
    await rig_run(handler)(rig.env, make_job(handler, rig.source_id))
    fetched = 1000 if handler == "sync" else 0
    assert source.counts == {"fetch": fetched, "permissions": 2000, "gives": 20}
    assert source.gives == [50] * 20
    if isinstance(rig.connector, Grouping):
        first = [50] * 20 if handler == "sync" else [250] * 4
        sizes = [len(group) for group in rig.connector.groups]
        assert sorted(sizes, reverse=True) == sorted(first + [50] * 20, reverse=True)


@pytest.mark.parametrize("handler", HANDLERS)
async def test_the_size_grows_within_an_attempt(rig: Rig, handler: str) -> None:
    """Mutations: no growth; the permissions still read for 50 in a later attempt."""
    names = await stored(rig, 100)
    opened(rig, handler, names)
    source = Source(rig)
    made = dataclasses.replace(make_job(handler, rig.source_id), attempts=3)
    if isinstance(rig.connector, Grouping):
        rig.connector.calls.clear()
    await rig_run(handler)(rig.env, made)
    sizes = [3, 6, 12, 24, 48, 7]
    assert source.gives == sizes
    if isinstance(rig.connector, Grouping):
        assert [len(group) for group in rig.connector.groups] == [n for s in sizes for n in (s, s)]
    assert await seen_by(rig, names) == names
