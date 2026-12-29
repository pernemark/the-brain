"""A rate limit of the source in a sync (``docs/work/M12-20.md`` criteria 4 to 7, and 9).

Real PostgreSQL through the real ``sync`` handler; see ``limit_support`` for the fixtures.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from functools import partial

import psycopg
import pytest

from brain.core import ingest_writes
from brain.core.connector_api import ChangeBatch, Checkpoint, ItemGone, RateLimited, Source
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_connector import revision_of
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    SourceLimit,
    batch,
    change,
    is_current,
    last_run,
    limited_sync,
    log,
    pass_note,
    refused,
    run_sync,
)
from tests.core.retired_support import (
    A1,
    A2_PUBLIC,
    B1,
    B2,
    LOOSE,
    NEW,
    Callless,
    HoldRig,
    hold_rig,
)
from tests.permissions.support import scope

pytestmark = pytest.mark.anyio
METHODS = ("fetch", "permissions")
# what a changed item costs without the call: its permissions are read twice (M12-104) and the
# second fetch is its question (M12-100 decision 2)
COSTS = (*METHODS, "permissions", "fetch")
STORED = [f"s{n}-LIVE-CANARY-{n}" for n in range(8)]


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url, Callless) as made:  # each question is asked at once
        for item in STORED:
            made.add(item, "B", "g")
        await made.rig.sync()
        made.forget_reads()
        yield made


@pytest.fixture
def limit(hold: HoldRig) -> SourceLimit:
    return SourceLimit(hold)


# --- criterion 4: the item that meets the limit ---------------------------------------------------


@pytest.mark.parametrize("new", [False, True], ids=["stored", "new"])
@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("method", METHODS)
async def test_the_item_that_meets_the_limit_is_untouched(
    hold: HoldRig, limit: SourceLimit, method: str, position: int, new: bool
) -> None:
    """Mutations: catch the limit in ``fetch_item`` or in ``read_permissions``; save the
    checkpoint."""
    target = NEW if new else STORED[0]
    if new:
        hold.add(NEW, "B", "g")
    items = STORED[1:3]
    items.insert(position, target)
    for item in items:
        hold.edit(item)
    entries = [change(hold, item, f"k-{item}") for item in items]
    before = await hold.contents([target])
    later = await hold.contents(items[position + 1 :])
    checkpoint = await hold.rig.checkpoint()
    limit.reset((method, target))

    counts = await limited_sync(hold, batch(*entries))
    assert counts["left_out"] == 3 - position
    assert limit.late == []
    assert await hold.rig.checkpoint() == checkpoint
    if new:
        assert not await hold.exists(NEW)
    else:
        assert await hold.contents([target]) == before
        assert await hold.seen_by(target) == ALL
    assert await hold.contents(items[position + 1 :]) == later
    assert [await is_current(hold, item) for item in items[:position]] == [True] * position

    limit.reset()
    await run_sync(hold, batch(*entries))
    assert (await last_run(hold))[0] == "succeeded"
    assert await hold.rig.checkpoint() == "next"
    for item in items:
        assert await is_current(hold, item)
        assert await hold.seen_by(item) == ALL


# --- criterion 5: nothing is withheld -------------------------------------------------------------


async def test_what_needs_no_read_is_applied_on_both_sides_of_the_limit(
    hold: HoldRig, limit: SourceLimit
) -> None:
    """Mutations: roll the batch back; raise before the commit; read the entries after the limit;
    drop the deletions after it."""
    deleted, gone, revoked, met, late_deleted, late_refused, late_changed = STORED[:7]
    for item in (revoked, met, late_refused, late_changed):
        hold.edit(item)
    hold.rig.backend.items[revoked].principals = (hold.rig.principal("h"),)
    hold.connector.fail_fetch[gone] = ItemGone("gone")
    entries = [
        change(hold, deleted, "k1", "deleted"),
        change(hold, gone, "k2"),
        change(hold, revoked, "k3"),
        change(hold, met, "k4"),
        change(hold, late_deleted, "k5", "deleted"),
        refused(change(hold, late_refused, "k6")),
        change(hold, late_changed, "k7"),
    ]
    untouched = await hold.contents([met, late_changed])
    limit.reset(("permissions", met))

    counts = await limited_sync(hold, batch(*entries))
    assert (counts["deleted"], counts["changed"], counts["failed"]) == (3, 1, 1)
    assert limit.late == []
    for item in (deleted, gone, late_deleted):
        assert await hold.deleted(item)
    assert await hold.seen_by(revoked) == ONLY_H
    assert await hold.seen_by(late_refused) == []
    assert await hold.contents([met, late_changed]) == untouched
    assert late_changed not in hold.reads()


@pytest.mark.parametrize("first", ["meets", "after"])
@pytest.mark.parametrize("second", ["deleted", "refused", "refused deleted"])
async def test_an_entry_behind_a_left_out_one_only_hides_the_item(
    hold: HoldRig, limit: SourceLimit, first: str, second: str
) -> None:
    """Mutations: drop the later entry (the item stays visible), or apply it (its key is logged
    before the earlier entry's)."""
    item, other = STORED[:2]
    hold.edit(item)
    kind = "changed" if second == "refused" else "deleted"
    entries = [change(hold, item, "k1"), change(hold, item, "k2", kind)]
    if second.startswith("refused"):
        refused(entries[1])
    if first == "after":
        entries.insert(0, change(hold, other, "k0"))
    limit.reset(("fetch", entries[0].external_id))
    before = await hold.contents([item], ("asset_changes", "asset_revisions", "coverage_items"))

    await limited_sync(hold, batch(*entries))
    assert await hold.seen_by(item) == []
    assert not await hold.deleted(item)
    assert await hold.rig.current_evidence(item) == ("error", [])
    after = await hold.contents([item], ("asset_changes", "asset_revisions", "coverage_items"))
    assert after == before

    limit.reset()
    logged = len(await log(hold, item))
    await run_sync(hold, batch(*entries))
    assert await hold.seen_by(item) == []
    last = "failed" if second == "refused" else "deleted"
    assert await hold.deleted(item) is (last == "deleted")
    assert (await log(hold, item))[logged:] == [("changed", "k1"), (last, "k2")]


@pytest.mark.parametrize("left_out", [False, True])
async def test_a_move_into_a_retired_collection_behind_the_limit_hides_the_item(
    hold: HoldRig, limit: SourceLimit, left_out: bool
) -> None:
    """And the held ones get ``error`` evidence, no more (M12-96). Mutation: skip the retired check
    after the limit."""
    await hold.retire("A")
    held = [A1, A2_PUBLIC]
    stored = await hold.contents(held, ("asset_changes", "asset_revisions", "coverage_items"))
    entries = [change(hold, STORED[0], "k1")]
    if left_out:
        entries.append(change(hold, B2, "k2"))
    entries.append(change(hold, B2, "k3", collection_id="A"))
    entries += [change(hold, A2_PUBLIC, "k4"), refused(change(hold, A1, "k5"))]
    limit.reset(("fetch", STORED[0]))
    assert await hold.seen_by(B2) == ALL

    counts = await limited_sync(hold, batch(*entries))
    assert counts["retired"] == 3
    assert await hold.seen_by(B2) == []
    kept = await hold.contents(held, ("asset_changes", "asset_revisions", "coverage_items"))
    assert kept == stored
    for item in held:
        assert await hold.rig.current_evidence(item) == ("error", [])


async def test_an_item_hidden_behind_the_limit_is_visible_after_a_normal_retry(
    hold: HoldRig, limit: SourceLimit
) -> None:
    item = STORED[0]
    hold.edit(item)
    limit.reset(("permissions", item))
    await limited_sync(hold, batch(change(hold, item, "k1"), refused(change(hold, item, "k2"))))
    assert await hold.seen_by(item) == []
    limit.reset()
    await run_sync(hold, batch(change(hold, item, "k1"), change(hold, item, "k2")))
    assert await hold.seen_by(item) == ALL
    assert await is_current(hold, item)


@pytest.mark.parametrize("left_out", [False, True])
async def test_an_item_deleted_and_added_again_is_hidden_until_the_retry(
    hold: HoldRig, limit: SourceLimit, left_out: bool
) -> None:
    met, item = STORED[:2]
    entries = [change(hold, met, "k0")]
    if left_out:
        entries.append(change(hold, item, "k1"))
    entries.append(change(hold, item, "k2", "deleted"))
    hold.edit(item)
    entries.append(change(hold, item, "k3", "added"))
    limit.reset(("fetch", met))
    await limited_sync(hold, batch(*entries))
    assert await hold.seen_by(item) == []
    assert await hold.deleted(item) is not left_out
    limit.reset()
    await run_sync(hold, batch(*entries))
    assert await hold.seen_by(item) == ALL
    assert await is_current(hold, item)
    assert (await log(hold, item))[-2:] == [("deleted", "k2"), ("restored", "k3")]


async def test_a_write_that_fails_after_the_limit_is_the_run_s_error_and_nothing_is_kept(
    hold: HoldRig, limit: SourceLimit, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, met, deleted = STORED[:3]
    hold.edit(first)
    before = await hold.contents([first, met])

    async def broken(*args: object, **kwargs: object) -> None:
        raise LookupError

    monkeypatch.setattr(ingest_writes, "record_outcome", broken)
    limit.reset(("fetch", met))
    entries = [change(hold, i, f"k-{i}") for i in (first, met)]
    with pytest.raises(LookupError):
        await run_sync(hold, batch(*entries, change(hold, deleted, "k", "deleted")))
    assert (await last_run(hold))[1]["error_class"] == "LookupError"
    assert await hold.contents([first, met]) == before
    assert await hold.seen_by(deleted) == []  # hidden after the rollback, as before (M02-8 9)


# --- criterion 6: attempts advance ----------------------------------------------------------------


async def test_attempts_advance_through_a_batch_with_stable_keys(
    hold: HoldRig, limit: SourceLimit
) -> None:
    items = STORED[:6]
    for item in items:
        hold.edit(item)
    entries = [change(hold, item, f"k-{item}") for item in items]
    for attempt in range(3):
        limit.reset(budget=8)  # two items: a fetch, two permission reads and the question each
        if attempt < 2:
            await limited_sync(hold, batch(*entries))
        else:
            await run_sync(hold, batch(*entries))
        fresh = items[2 * attempt : 2 * attempt + 2]
        assert limit.answered == [(method, item) for item in fresh for method in COSTS]
        done = 2 * attempt + 2
        assert [await is_current(hold, i) for i in items] == [True] * done + [False] * (6 - done)
    assert await hold.rig.checkpoint() == "next"


async def test_chained_keys_never_apply_a_wrong_state_and_complete_once_the_budget_fits(
    hold: HoldRig, limit: SourceLimit, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each key names the item's last logged key, so a repeat of a committed entry has a new one."""
    items = STORED[:6]
    old = {item: await hold.rig.current_revision(item) for item in items}
    for item in items:
        hold.edit(item)
    revoked, removed = items[0], items[5]
    hold.rig.backend.items[revoked].principals = (hold.rig.principal("h"),)

    async def chained(source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        known = await source.known.lookup(items)
        return batch(
            *(
                change(
                    hold,
                    item,
                    "c-" + revision_of(str(known[item].change_key).encode()),
                    "deleted" if item == removed else "changed",
                )
                for item in items
            )
        )

    monkeypatch.setattr(hold.connector, "changes", chained)
    for _ in range(3):
        limit.reset(budget=8)
        with pytest.raises(RateLimited):
            await hold.rig.sync()
        assert limit.answered == [(method, item) for item in items[:2] for method in COSTS]
        assert [await is_current(hold, item) for item in items[:2]] == [True, True]
        assert await hold.seen_by(revoked) == ONLY_H
        for item in items[2:5]:
            assert await hold.rig.current_revision(item) == old[item]
            assert await hold.seen_by(item) == ALL
        assert await hold.deleted(removed)
    limit.reset(budget=20)
    await hold.rig.sync()
    assert [await is_current(hold, item) for item in items[:5]] == [True] * 5
    assert await hold.seen_by(revoked) == ONLY_H
    assert await hold.deleted(removed)


async def test_gone_items_are_deleted_and_fetched_once_more_by_the_next_attempt(
    hold: HoldRig, limit: SourceLimit
) -> None:
    items = STORED[:4]
    for item in items:
        hold.connector.fail_fetch[item] = ItemGone("gone")
    entries = [change(hold, item, f"k-{item}") for item in items]
    limit.reset(budget=2)
    await limited_sync(hold, batch(*entries))
    assert [await hold.deleted(item) for item in items] == [True, True, False, False]
    limit.reset(budget=4)
    await run_sync(hold, batch(*entries))
    assert limit.answered == [("fetch", item) for item in items]
    for item in items:
        assert await hold.deleted(item)
        assert (await log(hold, item))[1:] == [("deleted", f"gone:k-{item}")]


# --- criterion 7: the pass ------------------------------------------------------------------------


@pytest.mark.parametrize("complete", [False, True], ids=["partial batch", "last batch"])
async def test_a_limit_writes_no_pass_note_and_keeps_the_partial_flag(
    hold: HoldRig, limit: SourceLimit, complete: bool
) -> None:
    """Mutation: write the pass note at the limit."""
    first, met = STORED[:2]
    note = await pass_note(hold)
    assert [row[0] for row in note] == [False]
    one = batch(change(hold, first, "k1"), to="one", complete=False, partial=True)
    two = batch(change(hold, met, "k2"), to="two", complete=complete, partial=not complete)
    limit.reset(("fetch", met))
    await limited_sync(hold, one, two)
    assert await hold.rig.checkpoint() == "one"
    flag = "SELECT pass_partial FROM sync_checkpoints WHERE source_id = %s"
    assert await hold.rig.one(flag, hold.rig.source_id) is True
    assert await pass_note(hold) == note
    limit.reset()
    await run_sync(hold, batch(change(hold, met, "k2"), to="two"))
    assert [row[0] for row in await pass_note(hold)] == [True]


async def test_a_limit_in_a_whole_pass_does_not_mark_it_partial(
    hold: HoldRig, limit: SourceLimit
) -> None:
    limit.reset(("fetch", STORED[0]))
    await limited_sync(hold, batch(change(hold, STORED[0], "k"), complete=False, partial=True))
    flag = "SELECT pass_partial FROM sync_checkpoints WHERE source_id = %s"
    assert await hold.rig.one(flag, hold.rig.source_id) is False


async def test_a_limit_after_a_standstill_is_not_a_lack_of_progress(
    hold: HoldRig, limit: SourceLimit
) -> None:
    at = await hold.rig.checkpoint()
    assert at is not None
    limit.reset(("fetch", STORED[1]))
    await limited_sync(
        hold,
        batch(change(hold, STORED[0], "k1"), to=at, complete=False),
        batch(change(hold, STORED[1], "k2"), to=at, complete=False),
    )


async def test_a_limit_in_changes_writes_nothing(hold: HoldRig) -> None:
    items = [B1, B2, LOOSE, *STORED]
    before, note = await hold.contents(items), await pass_note(hold)
    checkpoint = await hold.rig.checkpoint()
    hold.edit(B1)
    hold.rig.backend.limit(5)
    with pytest.raises(RateLimited):
        await hold.rig.sync()
    assert await last_run(hold) == ("failed", {"error_class": "RateLimited"})
    assert await hold.contents(items) == before
    assert (await pass_note(hold), await hold.rig.checkpoint()) == (note, checkpoint)


# --- criterion 9: the freshness window still bounds it --------------------------------------------


async def test_an_untouched_item_expires_with_its_evidence(
    hold: HoldRig, limit: SourceLimit
) -> None:
    item, window = STORED[0], 86_400
    [(_, _, read_at)] = await hold.rig.evidence_rows(item)
    limit.reset(("permissions", item))
    await limited_sync(hold, batch(change(hold, item, "k")))
    assert [row[2] for row in await hold.rig.evidence_rows(item)] == [read_at]
    asset_id = (await hold.rig.asset(item))[0]
    alice = hold.subjects[0]
    async with await psycopg.AsyncConnection.connect(hold.rig.url, autocommit=True) as conn:
        for after, visible in ((window - 60, True), (window + 60, False)):
            now: datetime = read_at.astimezone(UTC) + timedelta(seconds=after)
            decision = await evaluator.decide(
                conn,
                alice,
                scope(hold.rig.source_id, principals=alice),
                asset_id,
                freshness=Freshness(window),
                clock=partial(lambda moment: moment, now),
            )
            assert decision.visible is visible
