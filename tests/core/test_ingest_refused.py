"""What only a ``sync`` does when the content store refuses writes (``docs/work/M12-95.md``
criteria 1, 5, 6 and 8): the entries of one item in their order, the batches behind, what a retry
reads, and the checkpoint. What it shares with a ``reconcile`` is in ``test_store_refuses``.

Real PostgreSQL through the real handler, the fake connector and store. Synthetic data only.
Visibility is asked of ``brain.permissions``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from brain.core import ingest_writes
from brain.core.catalog.errors import InvalidInput
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    ConnectorError,
    ItemDenied,
    RateLimited,
)
from brain.core.content_store import ContentStoreUnavailable
from brain.testing.fake_connector import revision_of
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    SourceLimit,
    batch,
    change,
    is_current,
    log,
    pass_note,
    refused,
    run_sync,
)
from tests.core.retired_support import A2_PUBLIC, B1, B2, LOOSE, NEW, HoldRig, hold_rig
from tests.core.store_refusal_support import Refusing, Tries, grant, principals
from tests.core.test_reconcile_unconfirmed import kept_part
from tests.core.test_store_refuses import with_many

pytestmark = pytest.mark.anyio


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


@pytest.fixture
def store(hold: HoldRig) -> Refusing:
    return Refusing(hold.rig.store)


@pytest.fixture
def tries(hold: HoldRig) -> Tries:
    return Tries(hold, "sync")


async def refused_sync(
    hold: HoldRig, *batches: ChangeBatch, error: type[Exception] = ContentStoreUnavailable
) -> dict[str, int]:
    with pytest.raises(error):
        await run_sync(hold, *batches)
    _, status, counts = (await hold.rig.runs())[-1]
    assert (status, counts.pop("error_class")) == ("failed", error.__name__)
    return counts


# --- criterion 5: several entries of one item -----------------------------------------------------

Entry = Callable[[HoldRig, str], Change]
LATER: dict[str, tuple[Entry, list[str], str]] = {  # who sees the item then, and its next log kind
    "a change": (lambda hold, key: change(hold, B1, key), ALL, "changed"),
    "a deletion": (lambda hold, key: change(hold, B1, key, "deleted"), [], "deleted"),
    "a refused entry": (lambda hold, key: refused(change(hold, B1, key)), [], "failed"),
    "a refused deletion": (
        lambda hold, key: refused(change(hold, B1, key, "deleted")),
        [],
        "deleted",
    ),
    "an addition": (lambda hold, key: change(hold, B1, key, "added"), ALL, "changed"),
}


@pytest.mark.parametrize("name", LATER)
async def test_an_entry_behind_the_refused_one_is_not_applied_out_of_order(
    hold: HoldRig, store: Refusing, name: str
) -> None:
    """The store refuses the first write only. Mutation: the later entry is applied."""
    later, seen, kind = LATER[name]
    hold.edit(B1)
    entries = [change(hold, B1, "k1"), later(hold, "k2"), change(hold, LOOSE, "k3")]
    kept, logged = await kept_part(hold, B1), await log(hold, B1)
    store.script = [True]
    counts = await refused_sync(hold, batch(*entries))
    assert await kept_part(hold, B1) == kept
    assert not await hold.deleted(B1)
    assert await hold.seen_by(B1) == seen
    assert (counts["not_stored"], counts["left_out"]) == (1, 1)
    assert (await log(hold, LOOSE))[-1][1] == "k3"  # another item behind it is applied

    await run_sync(hold, batch(*entries))
    assert (await log(hold, B1))[len(logged) :] == [("changed", "k1"), (kind, "k2")]
    assert await hold.deleted(B1) is (kind == "deleted")


async def test_a_deletion_and_an_addition_behind_it_keep_their_order(
    hold: HoldRig, store: Refusing
) -> None:
    hold.edit(B1)
    entries = [
        change(hold, B1, "k1"),
        change(hold, B1, "k2", "deleted"),
        change(hold, B1, "k3", "added"),
    ]
    logged = await log(hold, B1)
    store.script = [True]
    counts = await refused_sync(hold, batch(*entries))
    assert (counts["not_stored"], counts["left_out"]) == (1, 2)
    assert await hold.seen_by(B1) == []
    assert await log(hold, B1) == logged
    await run_sync(hold, batch(*entries))
    assert [key for _, key in (await log(hold, B1))[len(logged) :]] == ["k1", "k2", "k3"]
    assert await hold.seen_by(B1) == ALL
    assert await is_current(hold, B1)


@pytest.mark.parametrize("behind", ["added", "deleted"])
async def test_a_new_item_is_made_by_none_of_its_entries(
    hold: HoldRig, store: Refusing, behind: str
) -> None:
    hold.add(NEW, "B", "g")
    entries = [change(hold, NEW, "k1", "added"), change(hold, NEW, "k2", behind)]
    store.script = [True]
    await refused_sync(hold, batch(*entries))
    assert not await hold.exists(NEW)
    await run_sync(hold, batch(*entries))
    assert await hold.deleted(NEW) is (behind == "deleted")


async def test_an_entry_before_the_refused_one_stays_applied(
    hold: HoldRig, store: Refusing
) -> None:
    """The item is hidden until the retry (the amendment's point 8), whatever its rights say."""
    hold.edit(B1, "first")
    first = change(hold, B1, "k1")
    store.script = [False, True]
    counts = await refused_sync(hold, batch(first, change(hold, B1, "k2")))
    assert (counts["changed"], counts["not_stored"]) == (1, 1)
    assert await hold.rig.current_evidence(B1) == ("error", [])
    assert len(hold.connector.permission_reads) == 2  # of the first, twice: the second needs none
    assert await hold.seen_by(B1) == []
    fetched = len(hold.connector.fetched)
    await run_sync(hold, batch(first, change(hold, B1, "k2")))
    assert len(hold.connector.fetched) == fetched + 1  # the first has its key: not read again
    assert await hold.seen_by(B1) == ALL


# --- the amendment's point 8: an entry of the item was applied before the refused one -------------

FAULTS = ("error", "denied", "lagging")


def passing_fault(hold: HoldRig, tries: Tries, item: str, fault: str, at: int) -> None:
    """The first fetch of attempt ``at`` fails at the source, or still gives the old content."""
    old, met = hold.rig.backend.items[item].content, False

    async def fetch(name: str) -> None:
        nonlocal met
        hold.connector.lagging.clear()
        if met or name != item or tries.job.attempts != at:
            return
        met = True
        if fault == "error":
            raise ConnectorError("synthetic")
        if fault == "denied":
            raise ItemDenied("synthetic")
        hold.connector.lagging[item] = old

    hold.connector.hooks["fetch"] = fetch


@pytest.mark.parametrize("at", [1, 3])
@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("first", ["a rename", "the same revision"])
async def test_a_text_that_was_redacted_before_the_item_was_opened_reaches_nobody_new(
    hold: HoldRig, store: Refusing, tries: Tries, first: str, fault: str, at: int
) -> None:
    """The first entry finds the source with a passing fault; the object of the second is refused.
    The new reader never sees the text of before. The prior reader keeps it, unless the source
    denied the item or the first entry was applied (M12-100 decision 4 a, amendment 7).
    Mutation: the entry that was applied is not remembered."""
    backend = hold.rig.backend
    held = backend.items[B1]
    passing_fault(hold, tries, B1, fault, at)
    if first == "a rename":
        backend.rename(B1, "docs/renamed.txt")
    else:
        backend.change(B1, held.content)
    held.principals = principals(hold, "g", "h")
    backend.change(B1, b"redacted")
    store.contents = {b"redacted"}
    for attempt in range(1, 6):
        await tries.fails()
        assert not await hold.rig.sees(B1, "h")
        hidden = fault == "denied" or (fault, first) == ("error", "the same revision")
        assert await hold.rig.sees(B1, "g") is not (hidden and attempt >= at)
    for _ in range(2):
        await Tries(hold, "reconcile").fails()
        assert not await hold.rig.sees(B1, "h")
    store.accept()
    await Tries(hold, "sync").succeeds()
    assert await is_current(hold, B1)
    assert [await hold.rig.sees(B1, group) for group in ("g", "h")] == [True, True]


async def test_an_older_text_does_not_come_back_under_rights_that_were_wide_already(
    hold: HoldRig, store: Refusing
) -> None:
    """An older event with a lagging fetch brings the text of before; the source says that it no
    longer gives it. Mutation: the fetched content is written without a yes."""
    old = hold.rig.backend.items[B1].content
    grant(hold, B1, "g", "h")
    hold.edit(B1)
    held = hold.rig.backend.items[B1].content
    await hold.rig.sync()
    assert await hold.rig.sees(B1, "h")
    older = change(hold, B1, "k1", source_revision=revision_of(old))
    hold.connector.lagging[B1] = old
    hold.edit(B1, "newest")

    async def fetch(name: str) -> None:
        if len(hold.connector.fetched) == 2:
            hold.connector.lagging.clear()

    hold.forget_reads()
    hold.connector.hooks["fetch"] = fetch
    store.contents = {hold.rig.backend.items[B1].content}
    entries = (older, change(hold, B1, "k2"))
    await refused_sync(hold, batch(*entries))
    assert await hold.rig.current_revision(B1) == (revision_of(held), "fetched")
    assert await hold.seen_by(B1) == ALL
    store.accept()
    await run_sync(hold, batch(*entries))
    assert await is_current(hold, B1)
    assert await hold.seen_by(B1) == ALL


async def test_an_entry_of_an_earlier_batch_hides_nothing(hold: HoldRig, store: Refusing) -> None:
    """Mutation: what was applied is remembered over the batches of a run."""
    hold.edit(B1, "first")
    first = batch(change(hold, B1, "k1"), to="one", complete=False)
    hold.edit(B1, "second")
    second = batch(change(hold, B1, "k2"), to="two")
    store.script = [False, True]
    counts = await refused_sync(hold, first, second)
    assert (counts["changed"], counts["not_stored"]) == (1, 1)
    assert await hold.seen_by(B1) == ALL


async def test_an_entry_that_is_only_replayed_hides_nothing(hold: HoldRig, store: Refusing) -> None:
    """The attempt that applied it ended at the limit of the source."""
    hold.edit(B1, "first")
    first = change(hold, B1, "k1")
    limit = SourceLimit(hold)
    limit.reset(("fetch", B2))
    # the second entry of ``B1`` has the question of the first asked (M12-100 decision 3)
    entries = batch(first, change(hold, B1, "k1b"), change(hold, B2, "k2"))
    await refused_sync(hold, entries, error=RateLimited)
    limit.reset()
    hold.edit(B1, "second")
    store.everything = True
    counts = await refused_sync(hold, batch(first, change(hold, B1, "k3")))
    assert (counts["replayed"], counts["not_stored"]) == (1, 1)
    assert await hold.seen_by(B1) == ALL


async def test_a_move_into_a_retired_collection_hides_the_item_behind_a_refusal(
    hold: HoldRig, store: Refusing
) -> None:
    await hold.retire("A")
    moved = change(hold, B1, "k2", collection_id="A")
    store.script = [True]
    counts = await refused_sync(hold, batch(change(hold, B1, "k1"), moved))
    assert counts["retired"] == 1
    assert await hold.seen_by(B1) == []


# --- criteria 1 and 4: the batches ----------------------------------------------------------------


async def test_a_later_batch_waits_and_an_earlier_one_is_kept(
    hold: HoldRig, store: Refusing
) -> None:
    """Mutations: the checkpoint, the partial flag or the pass note saved."""
    for item in (B1, B2, LOOSE):
        hold.edit(item)
    first = batch(change(hold, B1, "k1"), to="one", complete=False, partial=True)
    second = batch(change(hold, B2, "k2"), to="two", complete=False)
    third = batch(change(hold, LOOSE, "k3"), to="three")
    note = await pass_note(hold)
    store.contents = {hold.rig.backend.items[B2].content}
    counts = await refused_sync(hold, first, second, third)
    assert (counts["fetched"], counts["not_stored"]) == (1, 1)
    assert [await is_current(hold, item) for item in (B1, B2, LOOSE)] == [True, False, False]
    assert await hold.rig.checkpoint() == "one"
    assert await pass_note(hold) == note
    partial = "SELECT pass_partial FROM sync_checkpoints WHERE source_id = %s"
    assert await hold.rig.one(partial, hold.rig.source_id) is True
    store.accept()
    await run_sync(hold, second, third)
    assert await hold.rig.checkpoint() == "three"


async def test_a_reconcile_brings_what_the_sync_does_not_reach(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    items = await with_many(hold)
    hold.connector.page_size = 1
    for item in items:
        hold.edit(item)
    store.contents = {hold.rig.backend.items[items[0]].content}
    await tries.fails()
    assert [await is_current(hold, item) for item in items] == [False] * 6
    counts = await Tries(hold, "reconcile").fails()
    assert (counts["changed"], counts["not_stored"]) == (5, 1)
    assert [await is_current(hold, item) for item in items] == [False] + [True] * 5


# --- criterion 6: what a retry reads again --------------------------------------------------------


async def test_every_attempt_reads_the_permissions_of_what_waits_once(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    items = await with_many(hold)
    for item in items:
        hold.edit(item)
    store.contents = {hold.rig.backend.items[items[2]].content}
    await tries.fails()
    # read twice (M12-104), but for the refused one, which ends before its second read
    assert sorted(hold.connector.permission_reads) == sorted(
        [*items, *(i for i in items if i != items[2])]
    )
    for _ in range(4):
        hold.forget_reads()
        counts = await tries.fails()
        assert hold.connector.permission_reads == hold.connector.fetched == [items[2]]
        assert (counts["replayed"], counts["not_stored"]) == (5, 1)


async def test_an_item_with_several_entries_is_read_once(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    for n in range(4):
        hold.edit(B1, f"edit {n}")
    store.everything = True
    hold.forget_reads()
    counts = await tries.fails()
    assert hold.connector.permission_reads == hold.connector.fetched == [B1]
    assert (counts["not_stored"], counts["left_out"]) == (1, 3)


async def test_a_right_withdrawn_with_its_event_between_two_attempts_goes_with_the_next(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    """The attempt before it had read the item; its evidence is younger than the job. Mutation: it
    is not read again."""
    grant(hold, B1, "g", "h")
    await hold.rig.sync()
    hold.edit(B2)  # stored by the first attempt, so the next one finds its key
    hold.edit(B1)
    store.contents = {hold.rig.backend.items[B1].content}
    await tries.fails()
    assert await hold.seen_by(B1) == ALL
    grant(hold, B1, "h")
    await tries.fails()
    assert await hold.seen_by(B1) == ONLY_H


@pytest.mark.parametrize("read", ["narrower", "wider"])
async def test_a_read_that_the_catalog_refuses_hides_the_item(
    hold: HoldRig, store: Refusing, tries: Tries, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """The guards of a connector stop such a read before, so the refusal is made here. The rest of
    the batch goes on. Mutation: the item is left as it is."""

    async def refuses(conn: Any, asset_id: Any, *rest: Any) -> None:
        raise InvalidInput("no")

    monkeypatch.setattr(ingest_writes, "record_withdrawal", refuses)
    hold.edit(B1)
    grant(hold, B1, *(("g",) if read == "narrower" else ("g", "h")))
    hold.rig.backend.delete(LOOSE)
    store.everything = True
    await tries.fails()
    assert await hold.rig.current_evidence(B1) == ("error", [])
    assert await hold.seen_by(B1) == []
    assert await hold.deleted(LOOSE)


# --- criterion 7: refused, and limited at the read of the permissions -----------------------------


async def test_the_last_entry_that_meets_both_counts_for_both(
    hold: HoldRig, store: Refusing
) -> None:
    hold.edit(B1)
    store.everything = True
    SourceLimit(hold).reset(("permissions", B1))
    entries = [change(hold, B1, "k1"), change(hold, B1, "k2", "deleted")]
    counts = await refused_sync(hold, batch(*entries), error=RateLimited)
    assert (counts["not_stored"], counts["left_out"]) == (1, 2)
    assert await hold.seen_by(B1) == []  # by the deletion behind it, which needs no read


# --- a restored item, and one the source says is gone ---------------------------------------------


async def test_an_item_that_comes_back_is_not_made_without_its_content(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    hold.rig.backend.delete(B1)
    await hold.rig.sync()
    held = hold.rig.backend.items[B1]
    held.deleted = False
    hold.rig.backend.change(B1, held.content)
    store.everything = True
    hold.forget_reads()
    counts = await tries.fails()
    assert counts["not_stored"] == 1
    assert hold.connector.permission_reads == []
    assert await hold.deleted(B1)


async def test_an_item_that_is_gone_is_deleted_after_a_refusal(
    hold: HoldRig, store: Refusing, tries: Tries
) -> None:
    hold.edit(B1)
    hold.edit(B2)
    hold.rig.backend.items[B2].deleted = True
    hold.rig.backend.items[A2_PUBLIC].principals = principals(hold, "h")
    store.everything = True
    counts = await tries.fails()
    assert (counts["gone"], counts["deleted"]) == (1, 1)
    assert await hold.deleted(B2)
