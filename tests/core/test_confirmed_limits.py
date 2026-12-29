"""A rate limit at each call a run makes (``docs/work/M12-100.md`` decision 8 and criterion 7), over
the real ``sync`` and ``reconcile`` handlers and real PostgreSQL.

SYNTHETIC FIXTURES. ``a`` is written again between its permissions and the question, so it is read
a second time; ``b`` and ``c`` are later items of the same run. The limit comes at the first call,
then at the second, and so on until a run ends without one.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.connector_api import ItemDenied, ItemGone, RateLimited
from tests.core.confirm_support import KINDS, open_to, text_of
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio
NAMES = ("a", "b", "c")
WHO = {"withdrawn": ("g",), "let in": ("g", "x", "h"), "both": ("g", "h")}


@pytest.fixture(params=KINDS, ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param) as made:
        yield made


async def start(rig: Rig, who: str) -> None:
    for name in NAMES:
        rig.add(name, b"old " + name.encode(), "g", "x")
    await rig.sync()
    for name in NAMES:
        rig.backend.change(name, b"new " + name.encode())
        open_to(rig, name, *WHO[who])


def limit_at(rig: Rig, call: int, second: type[Exception] | None, read: set[str]) -> dict[str, int]:
    """Raise at the ``call``th call of this run. ``a`` is written again before its first question,
    and its second ``fetch`` raises ``second``."""
    counts = {"calls": 0, "a fetched": 0, "raised": 0, "second": 0}
    rewritten = False

    def hook(name: str) -> Any:
        async def happen(*args: Any) -> None:
            nonlocal rewritten
            counts["calls"] += 1
            if counts["calls"] == call:
                counts["raised"] = 1
                raise RateLimited(1)
            if name == "permissions_read":
                read.add(args[0])
            if name == "permissions_read" and args[0] == "a" and not rewritten:
                rewritten = True
                rig.backend.change("a", b"newest a")
            if name == "fetch" and args[0] == "a":
                counts["a fetched"] += 1
                if second is not None and counts["a fetched"] >= 2:
                    counts["second"] = 1
                    raise second("synthetic")

        return happen

    for name in ("fetch", "permissions", "permissions_read", "gives"):
        rig.connector.hooks[name] = hook(name)
    return counts


async def check(rig: Rig, who: str, before: dict[str, Any], read: set[str]) -> None:
    """After a run that may have met the limit: nobody new has a text of before, and whoever was
    taken out does not see an item whose permissions the run read."""
    for name in NAMES:
        current = rig.backend.items[name].content
        if await rig.sees(name, "h"):
            assert who != "withdrawn"
            assert await text_of(rig, name) == current
        if who != "let in" and name in read:
            assert not await rig.sees(name, "x")
        if await rig.current_revision(name) != before[name]:
            assert await text_of(rig, name) == current


async def sweep(rig: Rig, handler: str, who: str, second: type[Exception] | None) -> int:
    run = rig.sync if handler == "sync" else rig.reconcile
    await start(rig, who)
    before = {name: await rig.current_revision(name) for name in NAMES}
    for call in range(1, 40):
        read: set[str] = set()
        counts = limit_at(rig, call, second, read)
        try:
            await run()
        except RateLimited:
            assert counts["raised"]
        await check(rig, who, before, read)
        if second is not None and counts["second"]:
            assert [await rig.sees("a", group) for group in "gxh"] == [False] * 3
            return call
        if not counts["raised"]:
            return call
        rig.connector.hooks.clear()
        await run()  # the next attempt ends the work
        for name in NAMES:
            assert await rig.sees(name, "g")
            assert await rig.sees(name, "h") is (who != "withdrawn")
            assert await rig.sees(name, "x") is (who == "let in")
            assert await text_of(rig, name) == rig.backend.items[name].content
        # the scene again, for a limit at the next call
        for name in NAMES:
            open_to(rig, name, "g", "x")
        await rig.reconcile()
        for name in NAMES:
            rig.backend.change(name, b"old %d " % call + name.encode())
        await rig.sync()
        for name in NAMES:
            rig.backend.change(name, b"new %d " % call + name.encode())
            open_to(rig, name, *WHO[who])
        before = {name: await rig.current_revision(name) for name in NAMES}
    raise AssertionError("the run did not end")


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("who", list(WHO))
async def test_a_limit_at_each_call(rig: Rig, handler: str, who: str) -> None:
    """Mutation: nothing written of an item that waits when a limit comes."""
    assert await sweep(rig, handler, who, None) > 6


@pytest.mark.parametrize("answer", [ItemGone, ItemDenied])
@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_a_limit_after_gone_or_denied(
    rig: Rig, handler: str, answer: type[Exception]
) -> None:
    """The deletion and the denial are written, whenever the limit comes after the answer."""
    await start(rig, "both")
    run = rig.sync if handler == "sync" else rig.reconcile
    for call in range(20, 0, -1):
        counts = limit_at(rig, call, answer, set())
        with contextlib.suppress(RateLimited):
            await run()
        if counts["second"]:
            assert [await rig.sees("a", group) for group in "gxh"] == [False] * 3
            return
        rig.connector.hooks.clear()
    raise AssertionError("the second fetch of a was not reached")
