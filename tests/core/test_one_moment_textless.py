"""An item without content, too large or not to be had, is found by its title and path: rights
that were never true at one moment let nobody in to it either (``docs/work/M12-104.md``,
clarification). SYNTHETIC FIXTURES. ``g`` has the item throughout, ``h`` passes one level alone.

Without ``still_gives`` a read of such an item counts only where the refused size names it
(``docs/work/M12-118.md``): after a fetch that just fails, whoever would gain does not, and an item
whose name is written so is seen by nobody (:func:`answers`).
"""

from __future__ import annotations

import contextlib
import dataclasses

import pytest

from brain.core.connector_api import ConnectorError, ItemTooLarge, RateLimited
from tests.core.engine_support import Rig
from tests.core.levels_support import add, answers, refuse, set_level, set_levels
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
    add(rig, "other", "g", "g")
    if state != "new":
        add(rig, "x", "gh", "g")
        refuse(rig, "x", error)
    await rig.sync()
    if state == "new":
        add(rig, "x", "gh", "g")
        refuse(rig, "x", error)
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
    assert await rig.sees("x", "g") is answers(rig, error)
    assert not await rig.sees("x", "h")


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("handler", HANDLERS)
async def test_what_is_opened_is_seen_after_the_same_run(
    rig: Rig, handler: str, error: type[ConnectorError]
) -> None:
    await textless(rig, "changed", error)
    set_levels(rig, "x", "gh", "gh")
    await run(rig, handler)
    assert await rig.sees("x", "g") is answers(rig, error)
    assert await rig.sees("x", "h") is answers(rig, error)


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_kept_answer_adds_nobody_and_a_withdrawal_counts(rig: Rig, handler: str) -> None:
    await textless(rig, "changed", ItemTooLarge)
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


async def had_then_lost(rig: Rig, handler: str, error: type[ConnectorError] | None = None) -> None:
    """``h`` may see ``x``, then is taken out at one level."""
    add(rig, "other", "g", "g")
    add(rig, "x", "gh", "gh")
    if error is not None:
        refuse(rig, "x", error)
    await rig.sync()
    assert await rig.sees("x", "h") is (error is None or answers(rig, error))


async def stays_out(rig: Rig, handler: str, seen: bool = True) -> None:
    """One read now names him, though he passes no two levels at once."""
    on_call(rig, "level", "x", 1, lambda: close_one_open_the_other(rig, "x"))
    await run(rig, handler)
    assert await rig.sees("x", "g") is seen
    assert not await rig.sees("x", "h")
    rig.connector.hooks.clear()
    await rig.reconcile()
    assert await rig.sees("x", "g") is seen
    assert not await rig.sees("x", "h")


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_new_name_is_not_shown_to_who_lost_the_item(
    rig: Rig, handler: str, error: type[ConnectorError]
) -> None:
    await had_then_lost(rig, handler, error)
    set_level(rig, "x", 1, "g")
    rig.backend.rename("x", "docs/new-name.txt")
    await stays_out(rig, handler, answers(rig, error))


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_new_item_under_a_deleted_id_has_nobody_from_before(
    rig: Rig, handler: str, error: type[ConnectorError]
) -> None:
    await had_then_lost(rig, handler, error)  # a deleted text is not brought back
    rig.backend.delete("x")
    await run(rig, handler)
    add(rig, "x", "gh", "g", content=b"another")
    rig.backend.items["x"].path = "docs/new-name.txt"
    last = rig.backend.events[-1]  # the source lists the item where it has it
    rig.backend.events[-1] = dataclasses.replace(last, path="docs/new-name.txt")
    await stays_out(rig, handler, answers(rig, error))


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_revision_without_text_has_nobody_from_the_text_before(
    rig: Rig, handler: str
) -> None:
    await had_then_lost(rig, handler)
    set_level(rig, "x", 1, "g")
    rig.backend.change("x", b"two")
    refuse(rig, "x", ItemTooLarge)
    await stays_out(rig, handler)


@pytest.mark.parametrize("handler", HANDLERS)
async def test_an_unproven_write_of_a_new_name_leaves_nobody(rig: Rig, handler: str) -> None:
    """The second read is a kept answer: not even whom both the old and the new evidence name."""
    await had_then_lost(rig, handler, ItemTooLarge)
    rig.backend.rename("x", "docs/new-name.txt")
    old = rig.env.clock()
    rig.connector.chosen_is_one_read = False
    on_call(rig, "permissions", "x", 2, lambda: rig.connector.read_at.update(x=old))
    await run(rig, handler)
    assert not await rig.sees("x", "g")
    assert not await rig.sees("x", "h")
    rig.connector.hooks.clear()
    rig.connector.read_at.clear()
    await rig.reconcile()
    assert await rig.sees("x", "g")
    assert await rig.sees("x", "h")
