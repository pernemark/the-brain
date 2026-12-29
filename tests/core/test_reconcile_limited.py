"""A rate limit of the source in a reconcile, and the retry that keeps the run's keys
(``docs/work/M12-20.md`` criteria 8 and 9).

Real PostgreSQL through the real ``reconcile`` handler; see ``limit_support`` for the fixtures.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from datetime import timedelta
from functools import partial
from typing import Any

import psycopg
import pytest

from brain.core.connector_api import ConnectorError, FetchedItem, ItemGone, RateLimited
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing.fake_connector import revision_of
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    SourceLimit,
    batch_size,
    is_current,
    last_run,
    limited_reconcile,
    log,
    pass_note,
    run_reconcile,
)
from tests.core.retired_support import A1, A2_PUBLIC, B1, Callless, HoldRig, hold_rig
from tests.permissions.support import scope

pytestmark = pytest.mark.anyio
REVOKED, GONE, MET, LATER, REFUSED, MISSING, MOVED = (
    f"{name}-LIVE-CANARY-{n}"
    for n, name in enumerate(("revoked", "gone", "met", "later", "refused", "missing", "moved"))
)


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    """The rig, with items listed in this order after the rig's own; ``MOVED`` is public."""
    # without the call each question is asked at once, so what was read before a limit is written
    async with hold_rig(engine_url, Callless) as made:
        for item in (REVOKED, GONE, MET, LATER, REFUSED, MISSING):
            made.add(item, "B", "g")
        made.add(MOVED, "B", "public")
        await made.rig.sync()
        made.forget_reads()
        yield made


@pytest.fixture
def limit(hold: HoldRig) -> SourceLimit:
    return SourceLimit(hold)


# --- criterion 8: one attempt ---------------------------------------------------------------------


@pytest.mark.parametrize("size", [1, 2, 100])
@pytest.mark.parametrize("met", [B1, MET], ids=["first slice", "later slice"])
@pytest.mark.parametrize("method", ["fetch", "permissions"])
async def test_what_was_read_or_needs_no_read_is_written_and_the_rest_is_untouched(
    hold: HoldRig, limit: SourceLimit, method: str, met: str, size: int
) -> None:
    """Mutations: catch the limit in ``read_permissions``; skip the missing deletions at a limit;
    take the items not reached as missing; skip the retired check after the limit; write the pass
    note."""
    await hold.retire("A")
    batch_size(hold, size)
    hold.quietly(*(partial(hold.edit, item) for item in (B1, GONE, MET, LATER, REFUSED)))
    hold.rig.backend.items[REVOKED].principals = (hold.rig.principal("h"),)
    hold.connector.fail_fetch[GONE] = ItemGone("gone")
    hold.refuse_listing(REFUSED)
    hold.rig.backend.remove(MISSING)
    hold.relist(MOVED, "A")
    held = await hold.contents([A1, A2_PUBLIC])
    reached = met == MET
    waiting = [MET, LATER] if reached else [B1, REVOKED, GONE, MET, LATER]
    untouched, note = await hold.contents(waiting), await pass_note(hold)
    limit.reset((method, met))

    await limited_reconcile(hold, "r1")
    assert limit.late == []
    assert await hold.contents(waiting) == untouched
    for item in waiting:
        assert await hold.seen_by(item) == ALL
    if reached:
        assert await is_current(hold, B1)
        assert await hold.seen_by(REVOKED) == ONLY_H
        assert await hold.deleted(GONE)
    assert await hold.seen_by(REFUSED) == []
    assert await hold.seen_by(MOVED) == []
    assert await hold.deleted(MISSING)
    assert await hold.contents([A1, A2_PUBLIC]) == held
    assert await pass_note(hold) == note

    limit.reset()
    await run_reconcile(hold, "r1", 2)
    assert (await last_run(hold))[0] == "succeeded"
    assert await pass_note(hold) != note
    for item in (B1, MET, LATER):
        assert await is_current(hold, item)
        assert await hold.seen_by(item) == ALL
    assert await hold.seen_by(REVOKED) == ONLY_H
    assert await hold.deleted(GONE)


async def test_a_limit_in_discover_changes_no_item(hold: HoldRig) -> None:
    items = list(hold.rig.backend.items)
    before = await hold.contents(items)
    hold.quietly(partial(hold.edit, MET))
    hold.rig.backend.remove(MISSING)
    hold.rig.backend.limit(5)
    with pytest.raises(RateLimited):
        await run_reconcile(hold, "r1")
    assert await last_run(hold) == ("failed", {"error_class": "RateLimited"})
    assert await hold.contents(items) == before


async def test_an_item_not_reached_expires_with_its_evidence(
    hold: HoldRig, limit: SourceLimit
) -> None:
    """Criterion 9."""
    window = 86_400
    [(_, _, read_at)] = await hold.rig.evidence_rows(LATER)
    limit.reset(("permissions", MET))
    await limited_reconcile(hold, "r1")
    asset_id = (await hold.rig.asset(LATER))[0]
    alice = hold.subjects[0]
    async with await psycopg.AsyncConnection.connect(hold.rig.url, autocommit=True) as conn:
        for after, visible in ((window - 60, True), (window + 60, False)):
            decision = await evaluator.decide(
                conn,
                alice,
                scope(hold.rig.source_id, principals=alice),
                asset_id,
                freshness=Freshness(window),
                clock=partial(lambda moment: moment, read_at + timedelta(seconds=after)),
            )
            assert decision.visible is visible


# --- criterion 8: the retry of the same job -------------------------------------------------------


async def stored(hold: HoldRig, item: str) -> dict[str, Any]:
    """What a subject that sees ``item`` is shown of it."""
    row = await hold.rig.one(
        "SELECT a.path, a.title, a.canonical_url, k.external_id, r.source_revision, "
        "r.content_hash FROM assets a JOIN asset_revisions r ON r.id = a.current_revision_id "
        "LEFT JOIN collections k ON k.id = a.collection_id "
        "WHERE a.source_id = %s AND a.external_id = %s",
        hold.rig.source_id,
        item,
    )
    return dict(zip(("path", "title", "link", "collection", "revision", "hash"), row, strict=True))


def show(hold: HoldRig, item: str, **fields: Any) -> None:
    """``fetch`` of ``item`` gives ``fields``."""

    def edit(found: FetchedItem) -> FetchedItem:
        return dataclasses.replace(found, **fields) if found.ref.external_id == item else found

    hold.connector.edit_fetched = edit


def open_to_h(hold: HoldRig, item: str) -> None:
    hold.rig.backend.items[item].principals = (hold.rig.principal("h"),)


async def first_attempt(hold: HoldRig, limit: SourceLimit) -> None:
    """``REVOKED`` is written as ``changed``; then the limit is met."""
    hold.quietly(partial(hold.edit, REVOKED, "first"))
    limit.reset(("fetch", MET))
    hold.quietly(partial(hold.edit, MET))
    await limited_reconcile(hold, "r1")
    assert (await log(hold, REVOKED))[-1][1].endswith(":changed")
    assert await is_current(hold, REVOKED)
    limit.reset()


CHANGES = ("content", "path", "collection", "title", "no title", "link", "hash")


@pytest.mark.parametrize("what", CHANGES)
async def test_a_replayed_write_never_shows_the_old_state_to_the_new_group(
    hold: HoldRig, limit: SourceLimit, what: str
) -> None:
    """Mutations: record the read whatever changed; compare only the revision; leave any one of the
    five values, or the content hash, out."""
    item = REVOKED
    hold.rig.backend.collection("C", "Collection C")
    if what in (
        "title",
        "no title",
        "link",
        "hash",
    ):  # a listing that names no revision is always fetched
        hold.connector.without_revision.add(item)
    await first_attempt(hold, limit)
    before = await stored(hold, item)
    expected = dict(before)

    open_to_h(hold, item)
    if what == "content":
        hold.quietly(partial(hold.edit, item, "second"))
        content = hold.rig.backend.items[item].content
        expected |= {"revision": revision_of(content), "hash": revision_of(content)[7:]}
    elif what == "path":
        hold.quietly(partial(hold.rig.backend.rename, item, "docs/renamed.txt"))
        expected |= {"path": "docs/renamed.txt", "title": "renamed.txt"}
        show(hold, item, title=before["title"])  # the path alone differs at the retry
    elif what == "collection":
        hold.relist(item, "C")
        expected["collection"] = "C"
    elif what == "title":
        show(hold, item, title="another title")
        expected["title"] = "another title"
    elif what == "no title":  # removed at the source (M12-23)
        show(hold, item, title="")
        expected["title"] = None
    elif what == "link":
        show(hold, item, canonical_url="https://example.invalid/moved")
        expected["link"] = "https://example.invalid/moved"
    else:  # the same source revision with other content: a source that breaks its own rule
        other = b"other content"
        show(hold, item, content=other)

    await run_reconcile(hold, "r1", 2)
    assert (await last_run(hold))[0] == "succeeded"
    assert await stored(hold, item) == before  # the key is a replay: the catalog is unchanged
    assert await hold.seen_by(item) == []

    if what == "path":
        hold.connector.edit_fetched = None
    await run_reconcile(hold, "r2")
    if what == "hash":  # a revision conflict: the failure record keeps the item hidden
        assert await hold.seen_by(item) == []
        return
    assert await stored(hold, item) == expected
    assert await hold.seen_by(item) == ONLY_H
    if what == "collection":
        await hold.retire("C")
        assert await hold.seen_by(item) == []


async def test_a_replayed_write_with_no_revision_to_compare_hides_the_item(
    hold: HoldRig, limit: SourceLimit
) -> None:
    """Mutation: take a missing revision as equal."""
    hold.connector.without_revision.add(REVOKED)
    await first_attempt(hold, limit)
    open_to_h(hold, REVOKED)
    hold.connector.fail_fetch[REVOKED] = ConnectorError("no answer")
    await run_reconcile(hold, "r1", 2)
    assert await hold.seen_by(REVOKED) == []


@pytest.mark.parametrize("listing", ["with a revision", "without one"])
async def test_a_replayed_write_of_an_unchanged_item_records_the_new_evidence(
    hold: HoldRig, limit: SourceLimit, listing: str
) -> None:
    if listing != "with a revision":
        hold.connector.without_revision.add(REVOKED)
    await first_attempt(hold, limit)
    before = await stored(hold, REVOKED)
    open_to_h(hold, REVOKED)
    await run_reconcile(hold, "r1", 2)
    assert await hold.seen_by(REVOKED) == ONLY_H
    assert await stored(hold, REVOKED) == before


async def test_an_item_the_first_attempt_created_is_written_normally_by_the_next(
    hold: HoldRig, limit: SourceLimit
) -> None:
    """Its key was ``added``; the later change has the key of ``changed``."""
    hold.quietly(partial(hold.rig.backend.remove, REVOKED))
    await run_reconcile(hold, "r0")
    new = "new-LIVE-CANARY-9"
    listed = dict(hold.rig.backend.items)
    hold.quietly(partial(hold.add, new, "B", "g"))
    created = hold.rig.backend.items.pop(new)
    hold.rig.backend.items = {new: created, **listed}
    after = "after-LIVE-CANARY-10"  # not held either, and listed later: read after ``new`` (M05-22)
    hold.quietly(partial(hold.add, after, "B", "g"))
    limit.reset(("permissions", after))
    await limited_reconcile(hold, "r1")
    assert await hold.seen_by(new) == ALL
    limit.reset()
    hold.quietly(partial(hold.edit, new, "second"))
    open_to_h(hold, new)
    await run_reconcile(hold, "r1", 2)
    assert await is_current(hold, new)
    assert await hold.seen_by(new) == ONLY_H
    assert [kind for kind, _ in await log(hold, new)] == ["added", "changed"]
