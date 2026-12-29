"""An item without content, too large or not to be had, is found by its title and path: rights
that were never true at one moment let nobody in to it either (``docs/work/M12-104.md``,
clarification). SYNTHETIC FIXTURES. ``g`` has the item throughout, ``h`` passes one level alone.
"""

from __future__ import annotations

import contextlib

import pytest

from brain.core.connector_api import ConnectorError, ItemTooLarge, RateLimited
from tests.core.engine_support import Rig
from tests.core.levels_support import add, set_level, set_levels
from tests.core.test_one_moment import (
    HANDLERS,
    close_one_open_the_other,
    event,
    on_call,
    rig,
    run,
    watched,
)

pytestmark = pytest.mark.anyio
__all__ = ["rig"]
ERRORS: list[type[ConnectorError]] = [ItemTooLarge, ConnectorError]


async def textless(rig: Rig, state: str, error: type[ConnectorError]) -> None:
    """``x`` has no content to be had; ``h`` passes its first level alone."""
    rig.connector.fail_fetch["x"] = error("synthetic")
    add(rig, "other", "g", "g")
    if state != "new":
        add(rig, "x", "gh", "g")
    await rig.sync()
    if state == "new":
        add(rig, "x", "gh", "g")
    elif state == "changed":
        event(rig, "x")


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("handler", HANDLERS)
@pytest.mark.parametrize("state", ["at rest", "changed", "new"])
async def test_two_changes_within_one_read_let_nobody_in(
    rig: Rig, handler: str, state: str, error: type[ConnectorError]
) -> None:
    await textless(rig, state, error)
    on_call(rig, "level", "x", 1, lambda: close_one_open_the_other(rig, "x"))
    saw = watched(rig, "x")
    await run(rig, handler)
    assert not any(h for _, h in saw)
    assert not await rig.sees("x", "h")
    await rig.reconcile()
    assert await rig.sees("x", "g")
    assert not await rig.sees("x", "h")


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("handler", HANDLERS)
async def test_what_is_opened_is_seen_after_the_same_run(
    rig: Rig, handler: str, error: type[ConnectorError]
) -> None:
    await textless(rig, "changed", error)
    set_levels(rig, "x", "gh", "gh")
    await run(rig, handler)
    assert await rig.sees("x", "g")
    assert await rig.sees("x", "h")


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_kept_answer_adds_nobody_and_a_withdrawal_counts(rig: Rig, handler: str) -> None:
    await textless(rig, "changed", ConnectorError)
    set_levels(rig, "x", "gk", "*")
    await run(rig, handler)
    event(rig, "x")
    set_level(rig, "x", 0, "gh")  # ``k`` is taken out, ``h`` let in
    old = rig.env.clock()
    rig.connector.chosen_is_one_read = False
    on_call(rig, "permissions", "x", 2, lambda: rig.connector.read_at.update(x=old))
    await run(rig, handler)
    assert await rig.sees("x", "g")
    assert not await rig.sees("x", "h")
    assert not await rig.sees("x", "k")


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_rate_limit_at_the_second_read_adds_nobody(rig: Rig, handler: str) -> None:
    await textless(rig, "changed", ItemTooLarge)
    set_level(rig, "x", 1, "gh")

    def limit() -> None:
        rig.connector.fail_permissions["x"] = RateLimited(1)

    on_call(rig, "permissions", "x", 2, limit)
    with contextlib.suppress(RateLimited):
        await run(rig, handler)
    assert await rig.sees("x", "g")
    assert not await rig.sees("x", "h")
    del rig.connector.fail_permissions["x"]
    rig.connector.hooks.clear()
    await run(rig, handler)
    assert await rig.sees("x", "h")
