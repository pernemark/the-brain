"""The collection of an item whose new content was not stored is written all the same, so that
retiring it hides the item at once: ``docs/work/M12-96.md``, amendments 2 and 3.

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and a
store that refuses. Synthetic data only. Visibility is asked of ``brain.permissions``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core import ingest_writes, reconcile_write
from brain.core.catalog import evidence, snapshot
from brain.core.catalog.errors import InvalidInput
from brain.core.connector_api import Change, Discovery, RateLimited
from brain.core.connector_values import DiscoveredItem
from brain.core.content_store import ContentStoreUnavailable
from brain.testing.fake_connector import revision_of
from tests.core.coverage_support import check, state_of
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
from tests.core.store_refusal_support import (
    HANDLERS,
    Refusing,
    Tries,
    grant,
    kept_but_place,
    principals,
)
from tests.core.test_retired_rights import reconcile_read

pytestmark = pytest.mark.anyio

STALE = ("stale", "newer_revision")
INDEXED = ("indexed", None)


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
    """Red on main. Mutations, in each handler: the collection is not written; the coverage stays
    ``indexed``."""
    before = await kept_but_place(hold, item)
    hold.move(item, "A")
    store.everything = True
    await tries.fails()
    assert await is_in(hold, item, "A")
    assert await kept_but_place(hold, item) == before
    assert await state_of(hold.rig, item) == STALE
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
    stayed = first == "B" and "delet" in second  # nothing named another collection
    assert await state_of(hold.rig, B1) == (INDEXED if stayed else STALE)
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
    assert await state_of(hold.rig, B1) == STALE
    assert await state_of(hold.rig, A1) == INDEXED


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
    is stored, or refused too. Mutation: the reconcile writes the collection it has listed."""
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
    assert "skipped_concurrent" not in counts
    assert ("not_stored" in counts) is not stored
    assert await is_current(hold, B1) is stored
    assert await is_in(hold, B1, "A")
    await hold.retire("A")
    assert await hold.seen_by(B1) == []


# --- a reconcile beside the collection-only write (the Security review of PR #813) ---------------


async def for_h(hold: HoldRig) -> str:
    """``B1`` is stored for ``h`` alone; the revision of the text that ``g`` may never see."""
    grant(hold, B1, "h")
    await hold.rig.sync()
    assert await hold.seen_by(B1) == ONLY_H
    hold.forget_reads()
    return revision_of(hold.rig.backend.items[B1].content)


def redacted_opened_moved(hold: HoldRig) -> None:
    held = hold.rig.backend.items[B1]
    held.principals = principals(hold, "g", "h")
    hold.move(B1, "A")


async def old_text_only_for_h(hold: HoldRig, old: str) -> None:
    current = await hold.rig.current_revision(B1)
    assert current is not None
    if current[0] == old:
        assert "alice" not in await hold.seen_by(B1)


@pytest.mark.parametrize("listed", ["A", "B"])
async def test_a_new_reader_does_not_see_the_old_text_after_a_reconcile_under_way(
    hold: HoldRig, store: Refusing, listed: str
) -> None:
    """The reconcile stored the redacted text and read the rights that go with it; a sync, whose
    store refuses, writes the collection before the reconcile writes. Mutations: the item counts
    as changed; it is written to the collection the reconcile has listed."""
    old = await for_h(hold)
    hold.quietly(lambda: redacted_opened_moved(hold))
    hold.relist(B1, listed)
    # one read, older than the sync's: a second would be made after it (M12-104)
    hold.rig.backend.at_one_moment = True

    async def placed() -> None:
        hold.relist(B1, "A")
        store.everything = True
        await refused_sync(hold, change(hold, B1, "k1"))
        assert await is_in(hold, B1, "A")
        store.accept()

    await reconcile_read(hold, B1, placed)
    await old_text_only_for_h(hold, old)
    # the sync read later and recorded who is in both (M12-100 decision 4 a), so this run's
    # earlier read loses; the next run gives the redacted text to the new reader
    assert await hold.seen_by(B1) == ONLY_H
    await hold.rig.reconcile()
    assert await hold.seen_by(B1) == ALL
    assert await is_current(hold, B1)
    assert await state_of(hold.rig, B1) == INDEXED
    await check(hold.rig)
    await hold.retire("A")
    assert await hold.seen_by(B1) == []


async def test_a_new_reader_of_an_item_that_changed_after_its_listing_sees_nothing_yet(
    hold: HoldRig, store: Refusing
) -> None:
    """The listing gave no reason to fetch it; then it is redacted, opened and moved, and its new
    rights are read. Mutation: the read of a placed item without content is recorded as it is."""
    old = await for_h(hold)

    async def edited(external_id: str) -> None:
        if external_id == B1:
            del hold.connector.hooks["permissions"]
            hold.quietly(lambda: redacted_opened_moved(hold))

    async def placed() -> None:
        store.everything = True
        await refused_sync(hold, change(hold, B1, "k1"))
        store.accept()

    hold.connector.hooks["permissions"] = edited
    await reconcile_read(hold, B1, placed)
    assert hold.connector.fetched.count(B1) == 1  # by the sync
    assert (await hold.rig.current_revision(B1))[0] == old
    assert await is_in(hold, B1, "A")
    assert await hold.seen_by(B1) == ONLY_H
    await hold.rig.reconcile()
    assert await hold.seen_by(B1) == ALL
    assert await is_current(hold, B1)


@pytest.mark.parametrize("ends", ["listing refused", "failure record"])
async def test_a_failure_record_leaves_a_placed_item_where_it_is(
    hold: HoldRig, store: Refusing, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """The reconcile listed it in ``B``. A guard, with no mutation: the record sets a
    collection only on an asset that it creates (``catalog.failures``). Content that the store
    refuses in the reconcile: ``test_a_reconcile_under_way_does_not_move_the_item_back``."""
    hold.quietly(lambda: hold.edit(B1, "listed"))

    async def placed(*names: str) -> None:
        if names and names[0] != B1:
            return
        hold.connector.hooks.clear()
        store.everything = True
        await refused_sync(hold, change(hold, B1, "k1", collection_id="A"))
        assert await is_in(hold, B1, "A")
        store.accept()

    def refuses(*_: Any) -> None:
        raise InvalidInput("no")

    if ends == "listing refused":
        hold.refuse_listing(B1)
        hold.connector.hooks["discover"] = placed
    else:
        monkeypatch.setattr(reconcile_write, "change_of", refuses)
        hold.connector.hooks["fetch"] = placed
    await hold.rig.reconcile()
    assert hold.connector.hooks == {}
    _, counts = await Tries(hold, "reconcile").last_run()
    assert counts["failed"] == 1
    assert await is_in(hold, B1, "A")
    assert await hold.seen_by(B1) == []
    await check(hold.rig)


@pytest.mark.parametrize("found", ["not listed", "gone at the fetch"])
async def test_a_deletion_that_a_reconcile_under_way_found_is_applied(
    hold: HoldRig, store: Refusing, found: str
) -> None:
    """D13. The sync has read the item before it was deleted, and commits the collection behind the
    snapshot of the reconcile. Mutation: the item counts as changed."""
    hold.quietly(lambda: hold.edit(B1, "listed"))

    async def placed_then_deleted(*names: str) -> None:
        if names and names[0] != B1:
            return
        hold.connector.hooks.clear()
        store.everything = True
        await refused_sync(hold, change(hold, B1, "k1", collection_id="A"))
        assert await is_in(hold, B1, "A")
        store.accept()
        hold.quietly(lambda: hold.rig.backend.delete(B1))

    hook = "discover" if found == "not listed" else "fetch"
    hold.connector.hooks[hook] = placed_then_deleted
    await hold.rig.reconcile()
    assert hold.connector.hooks == {}
    assert await hold.deleted(B1)
    assert await hold.seen_by(B1) == []
    _, counts = await Tries(hold, "reconcile").last_run()
    assert counts["deleted"] == 1


@pytest.mark.parametrize("works", [True, False])
async def test_a_listing_behind_a_move_does_not_open_the_old_text(
    hold: HoldRig, store: Refusing, works: bool
) -> None:
    """The listing names the move and the revision of before; ``fetch`` and the permissions give
    what is there now. The store works again, or refuses twice more. Mutation: the coverage stays
    ``indexed``, so nothing asks for a fetch."""
    old = await for_h(hold)
    redacted_opened_moved(hold)
    store.everything = True
    await Tries(hold, "sync").fails()
    assert await is_in(hold, B1, "A")

    def as_before(item: DiscoveredItem) -> DiscoveredItem:
        if item.ref.external_id != B1:
            return item
        return dataclasses.replace(item, ref=dataclasses.replace(item.ref, source_revision=old))

    def behind(found: Discovery) -> Discovery:
        return Discovery(found.collections, [as_before(item) for item in found.items])

    hold.connector.edit_discovery = behind
    for _ in range(0 if works else 2):
        await hold.rig.reconcile()
        assert (await hold.rig.current_revision(B1))[0] == old
        assert await hold.seen_by(B1) == ONLY_H
        assert await state_of(hold.rig, B1) == STALE
    store.accept()
    await hold.rig.reconcile()
    assert await hold.seen_by(B1) == ALL
    assert await is_current(hold, B1)
    assert await state_of(hold.rig, B1) == INDEXED


async def test_an_item_that_was_skipped_before_it_moved_is_fetched(
    hold: HoldRig, store: Refusing
) -> None:
    """Its listing agrees with what is stored, but for the content that was never stored.
    Mutation: a ``skipped`` revision with ``stale`` coverage asks for no fetch."""
    await for_h(hold)
    hold.quietly(lambda: hold.edit(B1, "large"))
    hold.rig.backend.skipped[B1] = "excluded"
    await hold.rig.reconcile()
    skipped = await hold.rig.current_revision(B1)
    assert skipped[1] == "skipped"
    hold.rig.backend.skipped.clear()
    hold.relist(B1, "A")
    store.everything = True
    await refused_sync(hold, change(hold, B1, "k1"))
    assert await state_of(hold.rig, B1) == STALE
    hold.rig.backend.items[B1].principals = principals(hold, "g", "h")
    await hold.rig.reconcile()
    assert await hold.rig.current_revision(B1) == skipped
    assert await hold.seen_by(B1) == ONLY_H
    store.accept()
    await hold.rig.reconcile()
    assert await is_current(hold, B1)
    assert await hold.seen_by(B1) == ALL
    assert await state_of(hold.rig, B1) == INDEXED
