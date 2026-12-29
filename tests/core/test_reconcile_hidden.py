"""A reconcile does not show an item that a sync hid after the reconcile's snapshot
(``docs/work/M05-21.md`` decisions 1 and 2, criteria 1 and 2).

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers; see ``limit_support`` for the
fixtures. Visibility is asked of ``brain.permissions``. The mutation a test turns red on is in its
docstring.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from typing import Any

import pytest

from brain.core.connector_api import Change, ConnectorError
from tests.core.coverage_support import state_of
from tests.core.engine_support import reconcile_between
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    SourceLimit,
    batch,
    change,
    is_current,
    limited_sync,
    refused,
    run_sync,
)
from tests.core.retired_support import NEW, Callless, HoldRig, hold_rig
from tests.core.test_reconcile_denied import make_denied
from tests.core.test_reconcile_unconfirmed import INDEXED, STATES, kept_part
from tests.core.text_support import Scripted

pytestmark = pytest.mark.anyio

CHECKED = {**STATES, "denied": make_denied}  # the states a reconcile fetches an item again in
ITEM, MET = "item-LIVE-CANARY-1", "met-LIVE-CANARY-2"
# where the reconcile waits: before and after its listing, and after it read the item's evidence
HOOKS = ("discover", "discovered", "permissions_read")
MODES = ("refreshed", "written", "changed by the sync", "created by the sync")


@asynccontextmanager
async def listing_item_first(url: str, cls: type[Scripted] = Scripted) -> AsyncIterator[HoldRig]:
    """The rig, with ``ITEM`` listed first."""
    async with hold_rig(url, cls) as made:
        for item in (ITEM, MET):
            made.add(item, "B", "g")
        await made.rig.sync()
        listed_first(made, ITEM)
        made.forget_reads()
        yield made


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with listing_item_first(engine_url) as made:
        yield made


@pytest.fixture
async def callless(engine_url: str) -> AsyncIterator[HoldRig]:
    async with listing_item_first(engine_url, Callless) as made:
        yield made


def listed_first(hold: HoldRig, item: str) -> None:
    items = hold.rig.backend.items
    hold.rig.backend.items = {item: items[item], **items}


def ending(hold: HoldRig, item: str, how: str) -> list[Change]:
    """An entry of ``item``, and one behind it that hides the item while the first is left out."""
    last = change(hold, item, "k2", "deleted") if how == "deleted" else change(hold, item, "k2")
    return [change(hold, item, "k1"), last if how == "deleted" else refused(last)]


async def hide(hold: HoldRig, *entries: Change, applied: tuple[Change, ...] = ()) -> None:
    """A sync that applies ``applied`` and meets the limit at ``MET``, before ``entries``."""
    limit = SourceLimit(hold)
    limit.reset(("fetch", MET))
    await limited_sync(hold, batch(*applied, change(hold, MET, "k-met"), *entries))
    hold.connector.hooks.clear()


async def reconcile_counts(hold: HoldRig) -> dict[str, Any]:
    [(status, counts)] = [run[1:] for run in await hold.rig.runs() if run[0] == "reconcile"]
    assert status == "succeeded"
    return counts


# --- criterion 1 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("hook", HOOKS)
@pytest.mark.parametrize("how", ["deleted", "refused"])
@pytest.mark.parametrize("mode", MODES)
async def test_an_item_hidden_during_a_reconcile_stays_hidden_until_the_retry(
    callless: HoldRig, mode: str, how: str, hook: str
) -> None:
    """Mutations: drop the comparison; record the read on a changed item, or on an unchanged one."""
    hold = callless  # the entry is written before the limit (decision 8)
    item = NEW if mode == "created by the sync" else ITEM
    if item == NEW:
        hold.quietly(partial(hold.add, NEW, "B", "g"))
        listed_first(hold, NEW)
    if mode == "written":
        hold.quietly(partial(hold.edit, ITEM))
    entries: list[Change] = []

    async def between() -> None:
        applied: tuple[Change, ...] = ()
        if mode.endswith("by the sync"):
            if item == ITEM:
                hold.quietly(partial(hold.edit, ITEM))
            applied = (change(hold, item, "k0", "changed" if item == ITEM else "added"),)
        entries.extend(ending(hold, item, how))
        await hide(hold, *entries, applied=applied)
        assert await hold.seen_by(item) == []

    await reconcile_between(hold.rig, hook, between)
    assert item in hold.connector.permission_reads
    assert await hold.seen_by(item) == []
    assert not await hold.deleted(item)
    assert await is_current(hold, item)  # what is not evidence is written as ever
    counts = await reconcile_counts(hold)
    assert counts["left_hidden"] == 1
    assert counts.get("skipped_concurrent", 0) == int(mode.endswith("by the sync"))
    assert await hold.seen_by(MET) == ALL

    if how == "refused":  # the source gives an acceptable title now
        entries[1] = change(hold, item, "k2")
    await run_sync(hold, batch(change(hold, MET, "k-met"), *entries))
    assert await hold.deleted(item) is (how == "deleted")
    assert await hold.seen_by(item) == ([] if how == "deleted" else ALL)


async def test_an_item_that_was_already_unreadable_is_shown_again(hold: HoldRig) -> None:
    """Mutation: compare the status alone."""
    hold.connector.fail_permissions[ITEM] = ConnectorError("no answer")
    hold.edit(ITEM)
    await hold.rig.sync()
    assert (await hold.rig.current_evidence(ITEM))[0] == "error"
    hold.connector.fail_permissions.clear()
    await hold.rig.reconcile()
    assert await hold.seen_by(ITEM) == ALL
    assert "left_hidden" not in await reconcile_counts(hold)


@pytest.mark.parametrize("failed", ["permissions", "retired"])
async def test_it_holds_whoever_wrote_the_error(hold: HoldRig, failed: str) -> None:
    async def between() -> None:
        if failed == "permissions":
            hold.connector.fail_permissions[ITEM] = ConnectorError("no answer")
            await run_sync(hold, batch(change(hold, ITEM, "k1")))
            hold.connector.fail_permissions.clear()
        else:
            await hold.retire("A")
            await run_sync(hold, batch(change(hold, ITEM, "k1", collection_id="A")))
        assert (await hold.rig.current_evidence(ITEM))[0] == "error"

    await reconcile_between(hold.rig, "discovered", between)
    assert await hold.seen_by(ITEM) == []
    await hold.rig.reconcile()  # its snapshot holds the error
    assert await hold.seen_by(ITEM) == ALL


@pytest.mark.parametrize("newer", ["the retry of the sync", "the reconcile"])
async def test_a_grant_of_the_retry_leaves_today_s_rule_in_force(hold: HoldRig, newer: str) -> None:
    """The later read of the two is current. Mutation: take any other evidence as hidden."""
    by_sync = newer == "the retry of the sync"
    to_h = (hold.rig.principal("h"),)

    async def between() -> None:
        entries = ending(hold, ITEM, "refused")
        await hide(hold, *entries)
        if by_sync:
            hold.rig.backend.items[ITEM].principals = to_h
        await run_sync(hold, batch(entries[0]))
        assert await hold.seen_by(ITEM) == (ONLY_H if by_sync else ALL)
        hold.rig.backend.items[ITEM].principals = to_h

    await reconcile_between(hold.rig, "permissions_read" if by_sync else "discovered", between)
    # Where the sync's read came after the reconcile's snapshot, the reconcile's later read only
    # takes away (M12-100 decision 7): the next reconcile gives.
    assert await hold.seen_by(ITEM) == (ONLY_H if by_sync else [])
    assert "left_hidden" not in await reconcile_counts(hold)
    await hold.rig.reconcile()
    assert await hold.seen_by(ITEM) == ONLY_H


async def test_a_reconcile_that_starts_after_the_hide_shows_a_listed_item(hold: HoldRig) -> None:
    await hide(hold, *ending(hold, ITEM, "deleted"))
    assert await hold.seen_by(ITEM) == []
    await hold.rig.reconcile()
    assert await hold.seen_by(ITEM) == ALL


@pytest.mark.parametrize("name", list(CHECKED))
@pytest.mark.parametrize("confirmed", [True, False])
async def test_an_item_checked_again_stays_hidden(
    hold: HoldRig, name: str, confirmed: bool
) -> None:
    """Mutation: record the read on an item kept as ``unconfirmed``."""
    await CHECKED[name](hold, ITEM)
    before, coverage = await kept_part(hold, ITEM), await state_of(hold.rig, ITEM)

    async def between() -> None:
        await hide(hold, *ending(hold, ITEM, "deleted"))
        assert await hold.seen_by(ITEM) == []
        if not confirmed:
            hold.connector.fail_fetch[ITEM] = ConnectorError("no answer")

    await reconcile_between(hold.rig, "discovered", between)
    assert ITEM in hold.connector.fetched
    assert await hold.seen_by(ITEM) == []
    counts = await reconcile_counts(hold)
    assert counts["left_hidden"] == 1
    if confirmed:
        assert await state_of(hold.rig, ITEM) == INDEXED
    else:
        assert (await kept_part(hold, ITEM), counts["unconfirmed"]) == (before, 1)
        assert await state_of(hold.rig, ITEM) == coverage


# --- criterion 2 ----------------------------------------------------------------------------------


async def test_an_item_the_repeated_batch_no_longer_names_waits_for_the_next_reconcile(
    hold: HoldRig,
) -> None:
    await hide(hold, *ending(hold, ITEM, "deleted"))
    await run_sync(hold, batch(change(hold, MET, "k-met")))
    assert await hold.seen_by(ITEM) == []
    await hold.rig.reconcile()
    assert await hold.seen_by(ITEM) == ALL
