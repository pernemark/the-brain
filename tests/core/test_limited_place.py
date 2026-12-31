"""The collection of an item that is left out at a rate limit is written all the same, so that
retiring it hides the item at once: ``docs/work/M12-113.md``.

SYNTHETIC FIXTURES: real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, with the
fake connector without ``still_gives``, with it, and with it and ``permissions_of``. Visibility is
asked of ``brain.permissions``. ``B1`` is stored in ``B`` for ``h``; the source moves it to ``A``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.connector_api import Change, ConnectorError, Discovery, RateLimited
from tests.core.coverage_support import check, state_of
from tests.core.group_support import Grouped
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    RETRY_AFTER,
    SourceLimit,
    batch,
    batch_size,
    change,
    is_current,
    limited_reconcile,
    limited_sync,
    refused,
    run_reconcile,
    run_sync,
)
from tests.core.retired_support import A1, B1, B2, LOOSE, Callless, HoldRig, hold_rig
from tests.core.store_refusal_support import (
    HANDLERS,
    Refusing,
    Tries,
    grant,
    kept_but_place,
    principals,
)
from tests.core.text_support import Scripted

pytestmark = pytest.mark.anyio

STALE = ("stale", "newer_revision")
INDEXED = ("indexed", None)
CONNECTORS = {"callless": Callless, "call": Scripted, "groups": Grouped}
# where the limit is met: at a read of the item itself, or of one that comes before it
POINTS = ("fetch", "permissions", "question", "fetch before", "permissions before")


@pytest.fixture(params=CONNECTORS)
async def hold(engine_url: str, request: pytest.FixtureRequest) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url, CONNECTORS[request.param]) as made:
        made.rig.backend.collection("C", "Collection C")
        yield made


async def is_in(hold: HoldRig, item: str, name: str) -> bool:
    return await hold.stored_in(item) == await hold.collection_id(name)


async def for_h(hold: HoldRig) -> None:
    grant(hold, B1, "h")
    await hold.rig.sync()
    assert await hold.seen_by(B1) == ONLY_H
    hold.forget_reads()


def before_of(handler: str) -> str:
    """An item whose read comes before that of ``B1``: in a reconcile the oldest read."""
    return LOOSE if handler == "sync" else A1


def limit_at(hold: HoldRig, point: str, handler: str) -> SourceLimit:
    limit = SourceLimit(hold)
    if point == "question":
        if isinstance(hold.connector, Callless):
            pytest.skip("no call to meet the limit at")

        async def met(*_: Any) -> None:
            raise RateLimited(RETRY_AFTER)

        hold.connector.still_gives = met  # type: ignore[assignment,method-assign]
    else:
        method, _, earlier = point.partition(" ")
        limit.reset((method, before_of(handler) if earlier else B1))
    return limit


async def limited(hold: HoldRig, handler: str, *entries: Change) -> dict[str, Any]:
    if handler == "sync":
        return await limited_sync(hold, batch(*entries))
    return await limited_reconcile(hold, "limited")


async def retry(hold: HoldRig, handler: str, *entries: Change) -> None:
    hold.connector.hooks.clear()
    hold.connector.__dict__.pop("still_gives", None)
    if handler == "sync":
        await run_sync(hold, batch(*entries))
    else:
        await run_reconcile(hold, "limited", attempt=2)


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("handler", HANDLERS)
async def test_retiring_the_new_collection_hides_the_item_at_once(
    hold: HoldRig, handler: str, point: str
) -> None:
    """Red on main. Mutations: only the item that met the limit is placed; only those behind it."""
    await for_h(hold)
    before = await kept_but_place(hold, B1)

    def moved() -> None:
        hold.move(B1, "A")
        hold.rig.backend.items[B1].principals = principals(hold, "g", "h")

    hold.quietly(moved)
    entries: tuple[Change, ...] = (change(hold, B1, "k1"),)
    if point.endswith("before"):
        hold.quietly(lambda: hold.edit(before_of(handler)))
        entries = (change(hold, before_of(handler), "k0"), *entries)
    limit_at(hold, point, handler)
    await limited(hold, handler, *entries)
    assert await is_in(hold, B1, "A")
    assert await kept_but_place(hold, B1) == before  # no key, revision or path
    assert await state_of(hold.rig, B1) == STALE
    assert await hold.seen_by(B1) == ONLY_H  # nobody new
    await check(hold.rig)

    await hold.retire("A")
    assert await hold.seen_by(B1) == []
    await hold.reinstate("A")
    await hold.retire("B")
    assert await hold.seen_by(B1) == ONLY_H
    await hold.reinstate("B")

    await retry(hold, handler, *entries)
    assert await is_in(hold, B1, "A")
    assert await is_current(hold, B1)
    assert await state_of(hold.rig, B1) == INDEXED
    assert await hold.seen_by(B1) == ALL
    await check(hold.rig)


def list_all_skipped(hold: HoldRig) -> None:
    """A listing that says ``skipped`` at the held revisions: nothing is fetched."""

    def edit(found: Discovery) -> Discovery:
        items = [
            dataclasses.replace(item, status="skipped", reason="too_large") for item in found.items
        ]
        return Discovery(found.collections, items)

    hold.connector.edit_discovery = edit


@pytest.mark.parametrize("point", ["permissions", "permissions before"])
async def test_an_item_that_is_not_fetched_is_placed(hold: HoldRig, point: str) -> None:
    """With ``permissions_of`` it is read in a group."""
    hold.relist(B1, "A")
    list_all_skipped(hold)
    limit_at(hold, point, "reconcile")
    await limited_reconcile(hold, "limited")
    assert B1 not in hold.connector.fetched
    assert await is_in(hold, B1, "A")
    assert await state_of(hold.rig, B1) == ("skipped", "too_large")  # what the listing says
    await hold.retire("A")
    assert await hold.seen_by(B1) == []


async def test_an_item_of_a_later_slice_waits(hold: HoldRig) -> None:
    batch_size(hold, 1)
    hold.relist(B1, "A")
    limit_at(hold, "permissions before", "reconcile")
    await limited_reconcile(hold, "limited")
    assert await is_in(hold, B1, "B")


@pytest.mark.parametrize("point", ["fetch", "fetch before"])
@pytest.mark.parametrize("handler", HANDLERS)
async def test_an_item_that_did_not_move_is_not_written(
    hold: HoldRig, handler: str, point: str
) -> None:
    """Mutation: ``stale`` is written where nothing moved."""
    hold.quietly(lambda: hold.edit(B1))
    entries: tuple[Change, ...] = (change(hold, B1, "k1"),)
    if point.endswith("before"):
        hold.quietly(lambda: hold.edit(before_of(handler)))
        entries = (change(hold, before_of(handler), "k0"), *entries)
    before = await hold.contents([B1])
    limit_at(hold, point, handler)
    await limited(hold, handler, *entries)
    assert await hold.contents([B1]) == before
    assert await state_of(hold.rig, B1) == INDEXED


@pytest.mark.parametrize("handler", HANDLERS)
async def test_an_item_of_a_retired_collection_is_not_shown_by_the_write(
    hold: HoldRig, handler: str
) -> None:
    """Mutation: the retired check comes after the write."""
    hold.quietly(lambda: hold.move(B1, "A"))
    await hold.retire("B")
    earlier = before_of(handler)
    hold.quietly(lambda: hold.edit(earlier))
    limit_at(hold, "fetch before", handler)
    await limited(hold, handler, change(hold, earlier, "k0"), change(hold, B1, "k1"))
    assert await is_in(hold, B1, "B")
    assert await hold.seen_by(B1) == []


async def test_a_collection_retired_while_a_reconcile_reads_keeps_its_item(
    hold: HoldRig,
) -> None:
    """The reader did not find it held. Mutation: written before the check under the lock."""
    hold.quietly(lambda: hold.move(B1, "A"))

    async def retired_then_met(external_id: str) -> None:
        if external_id == B1:
            await hold.retire("B")
            raise RateLimited(RETRY_AFTER)

    hold.connector.hooks["fetch"] = retired_then_met
    await limited_reconcile(hold, "limited")
    assert await is_in(hold, B1, "B")
    assert await hold.seen_by(B1) == []


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_move_into_a_retired_collection_hides_as_before(
    hold: HoldRig, handler: str
) -> None:
    hold.quietly(lambda: hold.move(B1, "A"))
    earlier = before_of(handler)
    hold.quietly(lambda: hold.edit(earlier))
    await hold.retire("A")
    limit = SourceLimit(hold)  # a reconcile does not read the held B1: the limit is at B2
    limit.reset(("fetch", earlier) if handler == "sync" else ("permissions", B2))
    await limited(hold, handler, change(hold, earlier, "k0"), change(hold, B1, "k1"))
    assert await is_in(hold, B1, "B")
    assert await hold.rig.current_evidence(B1) == ("error", [])


@pytest.mark.parametrize("point", ["fetch", "permissions"])
@pytest.mark.parametrize("by", ["placed", "changed"])
async def test_what_a_sync_wrote_while_the_reconcile_waits_stays(
    hold: HoldRig, by: str, point: str
) -> None:
    """The reconcile listed it in ``A``; a sync puts it into ``C``, its content stored or refused.
    Mutation: the listed collection over the one that the sync wrote."""
    hold.quietly(lambda: hold.move(B1, "A"))
    store = Refusing(hold.rig.store)

    async def meanwhile(external_id: str) -> None:
        if external_id != B1:
            return
        del hold.connector.hooks[point]
        hold.relist(B1, "C")
        store.everything = by == "placed"
        try:
            await run_sync(hold, batch(change(hold, B1, "k1")))
        except Exception:
            assert by == "placed"
        raise RateLimited(RETRY_AFTER)

    hold.connector.hooks[point] = meanwhile
    with pytest.raises(RateLimited):
        await run_reconcile(hold, "limited")
    _, counts = await Tries(hold, "reconcile").last_run()
    assert counts["error_class"] == "RateLimited"
    assert "skipped_concurrent" not in counts
    assert await is_in(hold, B1, "C")


@pytest.mark.parametrize(("first", "last"), [("A", "C"), ("C", "A")])
@pytest.mark.parametrize("second", ["changed", "refused", "deleted"])
async def test_the_last_left_out_entry_says_where_the_item_is(
    hold: HoldRig, first: str, last: str, second: str
) -> None:
    """A deletion behind hides the item and places nothing."""
    behind = change(hold, B1, "k2", "deleted" if second == "deleted" else "changed")
    if second != "deleted":
        behind = change(hold, B1, "k2", collection_id=last)
    if second == "refused":
        refused(behind)
    limit_at(hold, "fetch", "sync")
    await limited_sync(hold, batch(change(hold, B1, "k1", collection_id=first), behind))
    assert await is_in(hold, B1, first if second == "deleted" else last)
    assert await hold.seen_by(B1) == (ALL if second == "changed" else [])


async def test_an_entry_left_out_behind_one_that_was_applied(hold: HoldRig) -> None:
    hold.quietly(lambda: hold.move(B1, "A"))
    # without the call the first entry is asked about by a second fetch
    of_second = 3 if isinstance(hold.connector, Callless) else 2

    async def met(external_id: str) -> None:
        if hold.connector.fetched.count(B1) == of_second:
            raise RateLimited(RETRY_AFTER)

    hold.connector.hooks["fetch"] = met
    entries = (change(hold, B1, "k1"), change(hold, B1, "k2", collection_id="C"))
    await limited_sync(hold, batch(*entries))
    assert await is_current(hold, B1)  # the first was applied
    assert await is_in(hold, B1, "C")
    await hold.retire("C")
    assert await hold.seen_by(B1) == []


# what a run without a limit leaves after the move: the state before the move, and after it
SKIP = ("skipped", "too_large")
NO = ("denied", "denied")
AFTER_A_MOVE = {
    "skipped": (SKIP, SKIP),
    "denied": (NO, NO),
    "held, listed skipped": (INDEXED, SKIP),
    "denied, then available": (NO, INDEXED),
    "skipped, then available": (SKIP, INDEXED),
}


async def in_state(hold: HoldRig, state: str) -> None:
    """``B1`` as ``state`` says, still in ``B``."""
    if state.startswith(("skipped", "denied")):
        hold.quietly(lambda: hold.edit(B1))
        if state.startswith("skipped"):
            list_all_skipped(hold)
        else:
            hold.rig.backend.denied.add(B1)
        await hold.rig.reconcile()
    else:
        list_all_skipped(hold)
    if state.endswith("then available"):
        hold.connector.edit_discovery = None
        hold.rig.backend.denied.discard(B1)


@pytest.mark.parametrize("met", [False, True])
@pytest.mark.parametrize("state", AFTER_A_MOVE)
async def test_after_the_retry_it_is_as_if_there_had_been_no_limit(
    hold: HoldRig, state: str, met: bool
) -> None:
    """For an item whose state does not come from a text that waits (the review of PR #895):
    also after a later reconcile. ``met`` False is the run without a limit."""
    before, after = AFTER_A_MOVE[state]
    await in_state(hold, state)
    assert await state_of(hold.rig, B1) == before
    seen = await hold.seen_by(B1)
    hold.relist(B1, "A")
    if met:
        limit_at(hold, "permissions before", "reconcile")
        await limited_reconcile(hold, "moved")
        assert await is_in(hold, B1, "A")
        assert await hold.seen_by(B1) == seen
        hold.connector.hooks.clear()
    await run_reconcile(hold, "moved", attempt=2)
    assert await state_of(hold.rig, B1) == after
    await run_reconcile(hold, "later")
    assert await state_of(hold.rig, B1) == after
    assert await is_in(hold, B1, "A")
    await check(hold.rig)


@pytest.mark.parametrize("state", ["skipped", "denied"])
async def test_an_item_without_text_that_a_sync_left_out(hold: HoldRig, state: str) -> None:
    """A reconcile before the retry leaves what the item says; the retry applies the entry."""
    before = AFTER_A_MOVE[state][0]
    await in_state(hold, state)
    hold.quietly(lambda: hold.relist(B1, "A"))
    entry = change(hold, B1, "moved")
    limit_at(hold, "fetch", "sync")
    await limited_sync(hold, batch(entry))
    assert await is_in(hold, B1, "A")
    assert await state_of(hold.rig, B1) == before
    hold.connector.hooks.clear()
    await run_reconcile(hold, "between")
    assert await state_of(hold.rig, B1) == before
    await run_sync(hold, batch(entry))
    # the source denies it still; the skip was the listing's, so a fetch brings the content
    assert await state_of(hold.rig, B1) == (INDEXED if state == "skipped" else before)
    await check(hold.rig)


async def test_a_failed_item_keeps_its_coverage_at_a_limit(hold: HoldRig) -> None:
    """From the review of PR #895 (``docs/work/M12-116.md``). Mutation: ``left_step`` keeps
    ``denied`` alone."""
    hold.rig.connector.fail_fetch[B1] = ConnectorError("synthetic")
    await run_sync(hold, batch(change(hold, B1, "k0")))
    assert (await state_of(hold.rig, B1))[0] == "failed"  # type: ignore[index]
    failed = await state_of(hold.rig, B1)
    hold.rig.connector.fail_fetch.clear()
    hold.quietly(lambda: hold.relist(B1, "A"))
    limit_at(hold, "fetch", "sync")
    await limited_sync(hold, batch(change(hold, B1, "k1")))
    assert await is_in(hold, B1, "A")
    assert await state_of(hold.rig, B1) == failed


async def test_an_item_whose_question_met_the_limit_and_did_not_move_is_not_written(
    hold: HoldRig,
) -> None:
    """From the review of PR #895. Mutation: ``reconcile_place.place`` writes without comparing
    the listed collection with the stored one."""
    hold.quietly(
        lambda: setattr(hold.rig.backend.items[B1], "principals", principals(hold, "g", "h"))
    )
    before = await hold.contents([B1])
    limit_at(hold, "question", "reconcile")
    await limited_reconcile(hold, "limited")
    assert await hold.contents([B1]) == before
    assert await state_of(hold.rig, B1) == INDEXED
