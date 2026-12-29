"""A failed ``fetch`` gives nobody anything, and what it could not bring is not written
(``docs/work/M12-100.md`` amendment, points 1, 2 and 7, and the scene of point 8), over the real
``sync`` and ``reconcile`` handlers and real PostgreSQL. SYNTHETIC FIXTURES.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    ContractViolation,
    DiscoveredItem,
    Discovery,
    ItemDenied,
    ItemTooLarge,
)
from brain.testing.fake_connector import revision_of
from tests.core.confirm_support import CLEAN, KINDS, SECRET, Calling, open_to, text_of
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio
ERRORS = [ConnectorError, ItemTooLarge]
OLD_PATH, NEW_PATH = "docs/a.txt", "docs/new.txt"


@pytest.fixture(params=KINDS, ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param) as made:
        yield made


async def state(rig: Rig, ext: str = "a") -> tuple[str, str | None]:
    found = await rig.one(
        "SELECT i.state, i.reason FROM coverage_items i JOIN assets a ON a.id = i.asset_id "
        "WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        ext,
    )
    return found[0], found[1]


async def seen(rig: Rig, ext: str = "a") -> str:
    return "".join([group for group in "gh" if await rig.sees(ext, group)])


@pytest.mark.parametrize("error", ERRORS)
async def test_a_move_whose_fetch_fails_writes_nothing_of_it(
    rig: Rig, error: type[Exception]
) -> None:
    """Mutations: the path written without the content; the call asked after a failed fetch."""
    rig.add("a", SECRET, "g")
    await rig.sync()
    if isinstance(rig.connector, Calling):
        rig.connector.asked.clear()
    rig.backend.rename("a", NEW_PATH)
    open_to(rig, "a", "g", "h")
    rig.connector.fail_fetch["a"] = error("synthetic")
    for run in (rig.sync, rig.reconcile, rig.reconcile):
        await run()
        assert (await rig.asset("a"))[1] == OLD_PATH
        assert await seen(rig) == "g"
        assert (await state(rig))[0] == "stale"
    if isinstance(rig.connector, Calling):
        assert rig.connector.asked == []
    rig.connector.fail_fetch.clear()
    await rig.reconcile()
    assert (await rig.asset("a"))[1] == NEW_PATH
    assert await seen(rig) == "gh"


@pytest.mark.parametrize("path", [OLD_PATH, NEW_PATH], ids=["same path", "new path"])
@pytest.mark.parametrize("error", ERRORS)
async def test_a_deleted_item_that_comes_back_without_content_stays_deleted(
    rig: Rig, error: type[Exception], path: str
) -> None:
    """Mutation: brought back without content."""
    rig.add("a", SECRET, "g")
    await rig.sync()
    rig.backend.delete("a")
    await rig.sync()
    rig.add("a", SECRET, "g", "h", path=path)
    rig.connector.fail_fetch["a"] = error("synthetic")
    for run in (rig.sync, rig.reconcile, rig.reconcile):
        await run()
        assert (await rig.asset("a"))[2] is True
        assert await seen(rig) == ""
    rig.connector.fail_fetch.clear()
    await rig.reconcile()
    assert (await rig.asset("a"))[1:3] == (path, False)
    assert await seen(rig) == "gh"


@pytest.mark.parametrize("held", [True, False], ids=["with content", "new"])
async def test_an_item_that_stays_denied_is_seen_by_nobody(rig: Rig, held: bool) -> None:
    """Amendment, point 1. Mutation: the permissions of a denied item recorded."""
    rig.add("a", b"one", "g")
    if held:
        await rig.sync()
        rig.backend.change("a", b"two")
    open_to(rig, "a", "g", "h")
    rig.backend.denied.add("a")
    for run in (rig.sync, rig.reconcile, rig.reconcile):
        await run()
        assert await seen(rig) == ""
        assert (await rig.current_evidence("a"))[0] == "error"
    rig.backend.denied.clear()
    await rig.reconcile()
    assert await seen(rig) == "gh"


async def test_a_skipped_item_that_is_still_too_large_is_fetched_once(engine_url: str) -> None:
    """Amendment, point 2. Mutation: the outcome ``skipped`` not written."""
    async with make_rig(engine_url, connector_cls=Calling) as rig:
        connector = rig.connector
        assert isinstance(connector, Calling)
        rig.add("a", SECRET, "g")
        connector.fail_fetch["a"] = ItemTooLarge("synthetic")
        await rig.sync()
        assert (await state(rig))[0] == "skipped"
        connector.fail_fetch.clear()
        connector.fail_gives = ConnectorError("synthetic")
        rig.backend.change("a", SECRET)  # an event at the revision that was skipped
        await rig.sync()
        assert (await state(rig))[0] == "stale"
        connector.fail_gives = None
        connector.fail_fetch["a"] = ItemTooLarge("synthetic")
        connector.fetched.clear()
        await rig.reconcile()
        assert (await state(rig))[0] == "skipped"
        await rig.reconcile()
        assert connector.fetched == ["a"]


# --- point 8: a revision that the item held before ---

FAILURES = [ConnectorError, ItemTooLarge, ContractViolation, ItemDenied]


async def two_revisions(rig: Rig) -> None:
    """``r1``, then ``r2``, both read by ``g``; the source then opens the item to ``h``."""
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")
    await rig.sync()
    open_to(rig, "a", "g", "h")


async def names_r1(rig: Rig, key: str = "again") -> None:
    held = rig.backend.items["a"]
    change = Change("changed", "a", key, path=held.path, source_revision=revision_of(b"one"))
    batch = ChangeBatch([change], Checkpoint(str(len(rig.backend.events))), True)

    async def scripted(source: Any, checkpoint: Any) -> ChangeBatch:
        return batch

    original = rig.connector.changes
    rig.connector.changes = scripted  # type: ignore[method-assign]
    try:
        await rig.sync()
    finally:
        rig.connector.changes = original  # type: ignore[method-assign]


def listed_at_r1(rig: Rig, **changes: Any) -> None:
    """The listing names ``r1`` for the item from now on."""
    listing = rig.connector.discover

    def old(item: DiscoveredItem) -> DiscoveredItem:
        ref = dataclasses.replace(item.ref, source_revision=revision_of(b"one"))
        return dataclasses.replace(item, ref=ref, **changes)

    async def discover(source: Any) -> Discovery:
        found = await listing(source)
        return Discovery(found.collections, [old(item) for item in found.items])

    rig.connector.discover = discover  # type: ignore[method-assign]


async def kept_r2(rig: Rig, denied: bool) -> None:
    assert await text_of(rig, "a") == b"two"
    assert await seen(rig) == ("" if denied else "g")


@pytest.mark.parametrize("error", FAILURES)
@pytest.mark.parametrize("by", ["event", "listing"])
async def test_an_old_revision_with_no_content_does_not_become_current(
    rig: Rig, by: str, error: type[Exception]
) -> None:
    """Amendment, point 8. Mutation: a held revision made current by a ``fetch`` without
    content."""
    await two_revisions(rig)
    rig.connector.fail_fetch["a"] = error("synthetic")
    if by == "event":
        await names_r1(rig)
    else:
        listed_at_r1(rig)
        await rig.reconcile()
    await kept_r2(rig, error is ItemDenied)


@pytest.mark.parametrize("by", ["event", "listing"])
async def test_an_old_revision_that_is_fetched_and_not_confirmed_does_not_become_current(
    rig: Rig, by: str
) -> None:
    """The ``fetch`` answers from a copy that still has ``r1``. Mutation: a held revision made
    current without a yes."""
    await two_revisions(rig)
    rig.connector.lagging["a"] = b"one"
    if by == "event":
        await names_r1(rig)
    else:
        listed_at_r1(rig)
        await rig.reconcile()
    if isinstance(rig.connector, Calling):
        await kept_r2(rig, False)
    else:  # without the call the second ``fetch`` of the same copy is all there is to ask
        assert await seen(rig) in ("g", "gh")


async def test_a_listing_that_skips_an_old_revision_does_not_make_it_current(rig: Rig) -> None:
    await two_revisions(rig)
    listed_at_r1(rig, status="skipped", reason="too_large")
    await rig.reconcile()
    await kept_r2(rig, False)


async def test_the_old_revision_becomes_current_when_a_fetch_brings_it(rig: Rig) -> None:
    await two_revisions(rig)
    rig.backend.change("a", b"one")
    await rig.sync()
    assert await text_of(rig, "a") == b"one"
    assert await seen(rig) == "gh"
    assert CLEAN != SECRET
