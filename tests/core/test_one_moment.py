"""Rights that were never true at one moment let nobody in (``docs/work/M12-104.md`` criteria 1, 3,
4 and 5), over the real ``sync`` and ``reconcile`` handlers and real PostgreSQL.

SYNTHETIC FIXTURES. Visibility is asked of ``brain.permissions``. ``g`` has the item throughout,
``h`` passes one level alone.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from brain.core import second_read
from brain.core.connector_api import ConnectorError, RateLimited
from brain.core.item_reads import KNOWN, Read
from tests.core.confirm_support import CLEAN, SECRET, Callless, open_to, text_of
from tests.core.engine_support import Rig, make_rig
from tests.core.group_support import Grouped
from tests.core.levels_support import (
    KINDS,
    Layered,
    LayeredCallless,
    LayeredGroups,
    add,
    principals,
    publish,
    set_level,
    set_levels,
)

pytestmark = pytest.mark.anyio
HANDLERS = ("sync", "reconcile")
OTHERS = ("other-1", "other-2")


@pytest.fixture(params=KINDS, ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param) as made:
        yield made


async def run(rig: Rig, handler: str) -> None:
    await (rig.sync() if handler == "sync" else rig.reconcile())


def event(rig: Rig, ext: str) -> None:
    """The item is listed as changed, with the content that it has."""
    rig.backend.change(ext, rig.backend.items[ext].content)


def on_call(rig: Rig, hook: str, ext: str, number: int, act: Callable[[], None]) -> None:
    """``act`` happens before the ``number``-th call of ``hook`` for ``ext`` from here on."""
    calls = [0]

    async def happen(external_id: str) -> None:
        if external_id == ext:
            calls[0] += 1
            if calls[0] == number:
                act()

    rig.connector.hooks[hook] = happen


def watched(rig: Rig, ext: str) -> list[tuple[bool, bool]]:
    """Whether ``g`` and ``h`` see the item, asked at every call of the source from here on."""
    seen: list[tuple[bool, bool]] = []

    def watch(hook: str) -> None:
        before = rig.connector.hooks.get(hook)

        async def look(*args: Any) -> None:
            if before is not None:
                await before(*args)
            seen.append((await rig.sees(ext, "g"), await rig.sees(ext, "h")))

        rig.connector.hooks[hook] = look

    for hook in ("fetch", "permissions", "gives"):
        watch(hook)
    return seen


def close_one_open_the_other(rig: Rig, ext: str) -> None:
    set_level(rig, ext, 0, "g")
    set_level(rig, ext, 1, "gh")


# --- criterion 1: two levels ------------------------------------------------------------------


@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("state", ["at rest", "changed", "new"])
async def test_two_changes_within_one_read_let_nobody_in(
    rig: Rig, handler: str, state: str
) -> None:
    """``h`` has the first level and not the second. Between the reads of the two, the first is
    closed to him and the second opened. Mutations: no second read; the second alone counted;
    those whom either names."""
    for ext in OTHERS:
        add(rig, ext, "g", "g")
    if state != "new":
        add(rig, "x", "gh", "g")
    await rig.sync()
    if state == "new":
        add(rig, "x", "gh", "g")
    elif state == "changed":
        rig.backend.change("x", CLEAN)
    else:
        event(rig, "x")
    on_call(rig, "level", "x", 1, lambda: close_one_open_the_other(rig, "x"))
    saw = watched(rig, "x") if state != "new" else []
    await run(rig, handler)
    assert set(saw) <= {(True, False)}  # at every call: ``g`` has it, ``h`` never
    assert not await rig.sees("x", "h")
    assert await rig.sees("x", "g")
    await rig.reconcile()
    assert await rig.sees("x", "g")
    assert await rig.sees("x", "h") is False


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_group_of_items_read_at_once(engine_url: str, handler: str) -> None:
    async with make_rig(engine_url, connector_cls=LayeredGroups) as rig:
        names = ["x", "y", "z"]
        for ext in names:
            add(rig, ext, "gh", "g")
        await rig.sync()
        for ext in names:
            event(rig, ext)
        done: set[str] = set()

        async def between(ext: str) -> None:
            if ext not in done:
                done.add(ext)
                close_one_open_the_other(rig, ext)

        rig.connector.hooks["level"] = between
        await run(rig, handler)
        assert done == set(names)
        for ext in names:
            assert not await rig.sees(ext, "h")
            assert await rig.sees(ext, "g")


# --- criterion 3: the ordinary days -----------------------------------------------------------


@pytest.mark.parametrize("handler", HANDLERS)
async def test_what_is_opened_is_seen_after_the_same_run(rig: Rig, handler: str) -> None:
    add(rig, "x", "g", "g")
    add(rig, "y", "g", "gh")
    await rig.sync()
    set_levels(rig, "x", "gh", "gh")
    set_level(rig, "y", 0, "*")
    event(rig, "x")
    event(rig, "y")
    add(rig, "new", "gh", "*")
    await run(rig, handler)
    for ext in ("x", "y"):
        assert await rig.sees(ext, "h"), ext
        assert await rig.sees(ext, "g"), ext
    if handler == "reconcile":
        await rig.sync()
    assert await rig.sees("new", "h")


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_group_swapped_between_the_two_reads(rig: Rig, handler: str) -> None:
    add(rig, "x", "g", "*")
    await rig.sync()
    set_level(rig, "x", 0, "h")
    event(rig, "x")
    on_call(rig, "permissions", "x", 2, lambda: set_level(rig, "x", 0, "k"))
    await run(rig, handler)
    for name in "ghk":
        assert not await rig.sees("x", name), name
    event(rig, "x")
    await rig.reconcile()
    assert await rig.sees("x", "k")
    assert not await rig.sees("x", "h")


# --- criterion 4: counted ---------------------------------------------------------------------


def reads(rig: Rig) -> list[str]:
    """Every call for one item or several, in order, from here on."""
    order: list[str] = []
    for hook in ("fetch", "permissions", "group_read", "gives"):

        async def note(*args: Any, hook: str = hook) -> None:
            order.append(hook)

        rig.connector.hooks[hook] = note
    return order


async def test_nobody_new_and_nothing_fetched_is_read_once(rig: Rig) -> None:
    add(rig, "x", "gh", "gh")
    await rig.sync()
    set_level(rig, "x", 0, "g")  # somebody is taken out, nobody is let in
    order = reads(rig)
    await rig.reconcile()  # a sync fetches what is listed, so only here is an item at rest
    assert order.count("permissions") + order.count("group_read") == 1
    assert "gives" not in order
    assert not await rig.sees("x", "h")


@pytest.mark.parametrize("at_one_moment", [True, False])
@pytest.mark.parametrize("change", ["opened", "changed"])
async def test_one_read_more_unless_the_evidence_was_true_at_one_moment(
    engine_url: str, at_one_moment: bool, change: str
) -> None:
    async with make_rig(engine_url, connector_cls=Layered) as rig:
        add(rig, "x", "g", "g")
        await rig.sync()
        rig.backend.at_one_moment = at_one_moment
        if change == "opened":
            set_levels(rig, "x", "gh", "gh")
        else:
            rig.backend.change("x", CLEAN)
        order = reads(rig)
        await rig.reconcile()
        first = ["fetch", "permissions"] if change == "changed" else ["permissions"]
        again = [] if at_one_moment else ["permissions"]
        assert order == [*first, *again, "gives"]


async def test_the_second_read_of_several_items_is_one_call(engine_url: str) -> None:
    names = [f"i{n:02}" for n in range(52)]
    async with make_rig(engine_url, connector_cls=LayeredGroups) as rig:
        for ext in names:
            add(rig, ext, "g", "g")
        await rig.sync()
        for ext in names:
            set_levels(rig, ext, "gh", "gh")
        connector: Any = rig.connector
        connector.calls.clear()
        await rig.reconcile()
        # the first read takes all 52 in one call; the second is made where the question is, for
        # up to 50 items at once
        assert [len(group) for group in connector.groups] == [52, 50, 2]
        assert connector.singles == []
        for ext in names:
            assert await rig.sees(ext, "h")


async def test_a_sync_with_both_calls_reads_all_at_once(engine_url: str) -> None:
    names = ["x", "y", "z"]
    async with make_rig(engine_url, connector_cls=LayeredGroups) as rig:
        for ext in names:
            add(rig, ext, "g", "g")
        await rig.sync()
        for ext in names:
            rig.backend.change(ext, CLEAN)
        connector: Any = rig.connector
        connector.calls.clear()
        connector.asked.clear()
        await rig.sync()
        together = ("group", *names)
        assert connector.calls == [*(("fetch", n) for n in names), together, together]
        assert connector.asked == [names]


@pytest.mark.parametrize("changed", [False, True])
async def test_the_price_of_reading_an_item_at_rest_once(rig: Rig, changed: bool) -> None:
    """``h`` lost the item before the run, and the one read at rest is mixed and names him: nobody
    is new, so he keeps what he had until the next reconcile (decision 3)."""
    add(rig, "x", "gh", "gh", content=SECRET)
    await rig.sync()
    set_level(rig, "x", 1, "g")
    if changed:
        rig.backend.change("x", CLEAN)

    def reopen() -> None:
        set_level(rig, "x", 0, "g")
        set_level(rig, "x", 1, "gh")

    on_call(rig, "level", "x", 1, reopen)
    await rig.reconcile()
    if changed:  # fetched content is read twice
        assert not await rig.sees("x", "h")
        assert await rig.sees("x", "g")
        assert await text_of(rig, "x") == CLEAN
    else:
        assert await rig.sees("x", "h")
        assert await text_of(rig, "x") == SECRET
    await rig.reconcile()
    assert not await rig.sees("x", "h")


# --- criterion 5: the second read -------------------------------------------------------------

# first rights of the run, rights before the second read, whom the result names
SECOND = {
    "fewer": ("gh", "g", "g"),
    "others": ("gh", "k", ""),
    "more": ("gh", "ghk", "gh"),
    "public": ("gh", "*", "gh"),
    "not public": ("*", "gh", "gh"),
    "nobody": ("gh", "", ""),
    "withdrawn in the first": ("hk", "ghk", "hk"),
}


@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("case", SECOND)
async def test_those_whom_both_reads_name(rig: Rig, handler: str, case: str) -> None:
    first, second, both = SECOND[case]
    add(rig, "x", "g", "*")
    await rig.sync()
    set_level(rig, "x", 0, first)
    event(rig, "x")
    on_call(rig, "permissions", "x", 2, lambda: set_level(rig, "x", 0, second))
    await run(rig, handler)
    for name in "ghk":
        assert await rig.sees("x", name) is (name in both), name
    assert await rig.current_evidence("x") == ("known", sorted(principals(rig, both)))


@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("status", ["unknown", "error"])
async def test_a_failed_second_read_is_what_is_recorded(
    rig: Rig, handler: str, status: str
) -> None:
    add(rig, "x", "g", "*")
    await rig.sync()
    set_level(rig, "x", 0, "gh")
    event(rig, "x")

    def fail() -> None:
        if status == "unknown":
            rig.backend.unknown.add("x")
        else:
            rig.connector.fail_permissions["x"] = ConnectorError("synthetic")

    on_call(rig, "permissions", "x", 2, fail)
    await run(rig, handler)
    assert await rig.current_evidence("x") == (status, [])
    assert not await rig.sees("x", "g")
    assert not await rig.sees("x", "h")


@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("first", ["gh", "h"])
async def test_a_rate_limit_at_the_second_read_keeps_what_the_first_took(
    rig: Rig, handler: str, first: str
) -> None:
    add(rig, "x", "g", "*")
    await rig.sync()
    set_level(rig, "x", 0, first)
    event(rig, "x")

    def limit() -> None:
        rig.connector.fail_permissions["x"] = RateLimited(1)

    on_call(rig, "permissions", "x", 2, limit)
    with contextlib.suppress(RateLimited):
        await run(rig, handler)
    assert not await rig.sees("x", "h")
    assert await rig.sees("x", "g") is ("g" in first)


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_kept_answer_is_no_second_read(rig: Rig, handler: str) -> None:
    add(rig, "x", "g", "*")
    await rig.sync()
    set_level(rig, "x", 0, "gh")
    event(rig, "x")
    old = rig.env.clock()  # from before the run, and fresh: only its age to the first read
    rig.connector.chosen_is_one_read = False
    on_call(rig, "permissions", "x", 2, lambda: rig.connector.read_at.update(x=old))
    await run(rig, handler)
    assert not await rig.sees("x", "h")
    assert await rig.sees("x", "g")


@pytest.mark.parametrize("kind", [Layered, LayeredCallless])
async def test_the_read_at_is_that_of_the_second_read(engine_url: str, kind: type[Layered]) -> None:
    async with make_rig(engine_url, connector_cls=kind) as rig:
        add(rig, "x", "g", "g")
        await rig.sync()
        set_levels(rig, "x", "gh", "gh")
        times: list[datetime] = []

        async def note(ext: str) -> None:
            times.append(rig.env.clock())

        rig.connector.hooks["permissions_read"] = note
        publish(rig, "x")
        await rig.reconcile()
        assert len(times) == 2
        read_at = (await rig.evidence_rows("x"))[-1][2]
        assert times[0] < read_at < times[1]


class GroupedCallless(Callless, Grouped):
    """``permissions_of`` and no ``still_gives``."""


async def test_a_limit_at_a_question_keeps_the_answers_before_it(engine_url: str) -> None:
    names = [f"i{n:02}" for n in range(30)]
    async with make_rig(engine_url, connector_cls=GroupedCallless) as rig:
        for ext in names:
            rig.add(ext, CLEAN)
            open_to(rig, ext, "g")
        await rig.sync()
        for ext in names:
            open_to(rig, ext, "g", "h")
        fetched: list[str] = []

        async def limited(ext: str) -> None:
            fetched.append(ext)
            if len(fetched) > 20:
                raise RateLimited(1)

        rig.connector.hooks["fetch"] = limited
        for opened in (20, 30):
            fetched.clear()
            with contextlib.suppress(RateLimited):
                await rig.reconcile()
            assert sum([await rig.sees(ext, "h") for ext in names]) == opened


@pytest.mark.parametrize(
    ("first", "second", "left_out"),
    [
        (["public"], ["public", "g"], False),
        (["public", "g"], ["public"], False),
        (["public"], ["g"], True),
        (["g", "h"], ["g"], True),
        (["g"], ["g"], False),
    ],
)
def test_left_out_only_where_somebody_was(
    first: list[str], second: list[str], left_out: bool
) -> None:
    then, later = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)
    read = second_read.agreed(
        Read(KNOWN, then, tuple(first), then), Read(KNOWN, later, tuple(second), later)
    )
    assert read is not None
    assert read.left_out is left_out
