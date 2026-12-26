"""The collection of an item whose new content was not stored is written all the same, so that
retiring it hides the item at once: ``docs/work/M12-96.md``, amendment 2.

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and a
store that refuses. Synthetic data only. Visibility is asked of ``brain.permissions``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core import ingest_writes
from brain.core.catalog import evidence, snapshot
from brain.core.catalog.errors import InvalidInput
from brain.core.connector_api import Change, RateLimited
from brain.core.content_store import ContentStoreUnavailable
from tests.core.coverage_support import check
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    SourceLimit,
    batch,
    change,
    is_current,
    refused,
    run_sync,
)
from tests.core.retired_support import A1, B1, B2, LOOSE, HoldRig, hold_rig
from tests.core.store_refusal_support import HANDLERS, Refusing, Tries, grant, kept_but_place
from tests.core.test_retired_rights import reconcile_read

pytestmark = pytest.mark.anyio


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


@pytest.fixture
def store(hold: HoldRig) -> Refusing:
    return Refusing(hold.rig.store)


@pytest.fixture(params=HANDLERS)
def tries(hold: HoldRig, request: pytest.FixtureRequest) -> Tries:
    return Tries(hold, request.param)


async def is_in(hold: HoldRig, item: str, name: str) -> bool:
    return await hold.stored_in(item) == await hold.collection_id(name)


async def make_unreadable(hold: HoldRig, item: str) -> None:
    async with await hold.connect() as conn:
        state = await snapshot.lock_asset(conn, hold.rig.source_id, item)
        assert state is not None
        await evidence.record_unreadable(conn, state.id, "error", hold.rig.clock())


async def refused_sync(
    hold: HoldRig, *entries: Change, error: type[Exception] = ContentStoreUnavailable
) -> None:
    """One batch, whose sync ends with this error."""
    with pytest.raises(error):
        await run_sync(hold, batch(*entries))


@pytest.mark.parametrize("item", [B1, LOOSE])
async def test_retiring_the_new_collection_hides_the_item_at_once(
    hold: HoldRig, store: Refusing, tries: Tries, item: str
) -> None:
    """Red on main. Mutation, in each handler: the collection is not written."""
    before = await kept_but_place(hold, item)
    hold.move(item, "A")
    store.everything = True
    await tries.fails()
    assert await is_in(hold, item, "A")
    assert await kept_but_place(hold, item) == before
    assert await hold.seen_by(item) == ALL
    await check(hold.rig)

    await hold.retire("A")
    assert await hold.seen_by(item) == []
    assert await hold.seen_by(B2) == ALL
    await hold.reinstate("A")
    store.accept()
    await hold.rig.reconcile()
    assert await hold.seen_by(item) == ALL
    assert await is_current(hold, item)
    await check(hold.rig)


async def test_who_lost_the_right_at_the_source_stays_out(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    grant(hold, B1, "g", "h")
    await hold.rig.sync()
    hold.move(B1, "A")
    grant(hold, B1, "h")
    store.everything = True
    await tries.fails()
    assert await hold.seen_by(B1) == ONLY_H
    await hold.retire("A")
    assert await hold.seen_by(B1) == []
    await hold.reinstate("A")
    assert await hold.seen_by(B1) == ONLY_H
    store.accept()
    await hold.rig.reconcile()
    assert await hold.seen_by(B1) == ONLY_H
    assert await is_current(hold, B1)


async def test_an_item_that_is_hidden_and_not_read_moves_too(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """Mutation: written only behind a read."""
    await make_unreadable(hold, B1)
    hold.move(B1, "A")
    store.everything = True
    await tries.fails()
    assert B1 not in hold.connector.permission_reads
    assert await is_in(hold, B1, "A")
    await check(hold.rig)


async def test_an_item_with_an_entry_applied_before_in_the_batch_moves_too(
    hold: HoldRig, store: Refusing
) -> None:
    """It is hidden unread (M12-95, the amendment's point 8)."""
    hold.edit(B1)
    store.script = [False, True]
    await refused_sync(hold, change(hold, B1, "k1"), change(hold, B1, "k2", collection_id="A"))
    assert await is_current(hold, B1)  # the first was applied
    assert await is_in(hold, B1, "A")
    assert await hold.seen_by(B1) == []


async def test_an_item_hidden_since_the_snapshot_moves_too(hold: HoldRig, store: Refusing) -> None:
    """A reconcile leaves what somebody else hid (``left_hidden``)."""
    hold.quietly(lambda: hold.move(B1, "A"))
    store.everything = True

    async def hidden(external_id: str) -> None:
        if external_id == B1:
            await make_unreadable(hold, B1)

    hold.connector.hooks["fetch"] = hidden
    counts = await Tries(hold, "reconcile").fails()
    assert counts["left_hidden"] == 1
    assert await is_in(hold, B1, "A")
    assert await hold.seen_by(B1) == []


@pytest.mark.parametrize("second", ["changed", "refused", "deleted", "refused deletion"])
@pytest.mark.parametrize(("first", "last"), [("A", "B"), ("B", "A")])
async def test_the_last_entry_of_a_batch_says_where_the_item_is(
    hold: HoldRig, store: Refusing, first: str, last: str, second: str
) -> None:
    """The second entry is left out. Mutations: the first of two counts, for each kind of entry; a
    deletion moves the item back. A deletion places nothing, so the first counts there."""
    if second == "deleted":
        behind = change(hold, B1, "k2", "deleted")
    elif second == "refused deletion":
        behind = refused(Change("deleted", B1, "k2", collection_id=last))
    else:
        behind = change(hold, B1, "k2", collection_id=last)
    if second == "refused":
        refused(behind)
    entries = (change(hold, B1, "k1", collection_id=first), behind)
    store.everything = True
    await refused_sync(hold, *entries)
    named, other = (first, last) if "delet" in second else (last, first)
    assert await is_in(hold, B1, named)
    assert await hold.seen_by(B1) == (ALL if second == "changed" else [])
    await hold.retire(other)
    assert await hold.seen_by(B1) == (ALL if second == "changed" else [])
    await hold.reinstate(other)
    await hold.retire(named)
    assert await hold.seen_by(B1) == []
    await check(hold.rig)


async def test_an_entry_without_a_collection_leaves_the_item_where_it_is(
    hold: HoldRig, store: Refusing
) -> None:
    store.everything = True
    await refused_sync(
        hold,
        change(hold, B1, "k1", collection_id="A"),
        change(hold, B1, "k2", collection_id=None),
        change(hold, A1, "k3", collection_id=None),
    )
    assert await is_in(hold, B1, "A")
    assert await is_in(hold, A1, "A")


async def test_the_collection_is_written_before_the_read_meets_a_limit(
    hold: HoldRig, store: Refusing
) -> None:
    """Also for the entry behind it. Mutation: the read comes first."""
    limit = SourceLimit(hold)
    limit.reset(("permissions", B1))
    store.everything = True
    await refused_sync(hold, change(hold, B1, "k1", collection_id="A"), error=RateLimited)
    assert await is_in(hold, B1, "A")
    limit.reset(("permissions", B1))
    await refused_sync(
        hold,
        change(hold, B1, "k1"),
        change(hold, B1, "k2", collection_id="B"),
        error=RateLimited,
    )
    assert await is_in(hold, B1, "B")


async def test_a_collection_that_the_catalog_refuses_hides_the_item(
    hold: HoldRig, store: Refusing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guards of a connector stop such an id before, so the refusal is made here. The rest of
    the batch goes on. Mutation: the item is left as it is."""

    async def refuses(*_: Any) -> None:
        raise InvalidInput("no")

    monkeypatch.setattr(ingest_writes, "set_collection", refuses)
    store.everything = True
    await refused_sync(
        hold, change(hold, B1, "k1", collection_id="A"), Change("deleted", LOOSE, "k2")
    )
    assert await hold.rig.current_evidence(B1) == ("error", [])
    assert await hold.seen_by(B1) == []
    assert await hold.deleted(LOOSE)


@pytest.mark.parametrize("stored", [False, True])
async def test_a_reconcile_under_way_does_not_move_the_item_back(
    hold: HoldRig, store: Refusing, stored: bool
) -> None:
    """It listed the item in ``B``; the write of a sync leaves no row in the log. Its own content
    is stored, or refused too. Mutation: ``snapshot.changed`` leaves the collection out."""
    hold.quietly(lambda: hold.edit(B1, "listed"))
    store.everything = not stored

    async def moved() -> None:
        store.everything = True
        hold.relist(B1, "A")
        await refused_sync(hold, change(hold, B1, "k1"))
        assert await is_in(hold, B1, "A")

    if stored:
        await reconcile_read(hold, B1, moved)
    else:
        with pytest.raises(ContentStoreUnavailable):
            await reconcile_read(hold, B1, moved)
    _, counts = await Tries(hold, "reconcile").last_run()
    assert counts["skipped_concurrent"] == 1
    assert ("not_stored" in counts) is not stored
    assert await is_in(hold, B1, "A")
    await hold.retire("A")
    assert await hold.seen_by(B1) == []
