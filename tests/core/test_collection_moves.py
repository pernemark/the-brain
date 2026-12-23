"""M12-15 criteria 1 to 3, 5 and 6: a reconcile applies a change of collection alone.

Synthetic data only (``tests/core/retired_support.py``: made-up source, collections and items);
real PostgreSQL and the fake connector. ``docs/work/M12-15.md`` lists the mutations each test
catches; criteria 4 and 7 are in ``tests/core/test_retired_hold.py``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Literal
from uuid import uuid4

import pytest

from brain.core.catalog.snapshot import AssetState, lock_asset, source_state
from brain.core.connector_api import Change, DiscoveredItem, ItemRef
from brain.core.reconcile_calc import needs_ingest
from tests.core.coverage_support import check, view
from tests.core.retired_support import B1, LOOSE, HoldRig, hold_rig

pytestmark = pytest.mark.anyio

ALL = ["alice", "bob", "indexer"]


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


# ---- criterion 1: the rule ----------------------------------------------------------------------


@pytest.mark.parametrize("status", ["available", "skipped"])
@pytest.mark.parametrize(
    ("stored", "named", "expected"),
    [
        ("B", "A", True),
        (None, "A", True),
        ("A", "A", False),
        ("A", None, False),
        (None, None, False),
    ],
)
def test_needs_ingest_compares_the_collection(
    status: Literal["available", "skipped"], stored: str | None, named: str | None, expected: bool
) -> None:
    state = AssetState(
        id=uuid4(),
        external_id="doc",
        deleted_at=None,
        current_revision_id=uuid4(),
        changes=1,
        revision_status="fetched",
        revision_source="r1",
        last_change="added",
        path="docs/doc.txt",
        collection=stored,
        coverage="indexed",
        evidence=uuid4(),
    )
    reason = "excluded" if status == "skipped" else None
    item = DiscoveredItem(ItemRef("doc", "docs/doc.txt", "r1"), named, status, reason)
    assert needs_ingest(state, item) is expected


async def test_snapshot_reads_the_collection(hold: HoldRig) -> None:
    async with await hold.connect() as conn:
        found = await source_state(conn, hold.rig.source_id)
        locked = await lock_asset(conn, hold.rig.source_id, B1)
    assert (found[B1].collection, found[LOOSE].collection) == ("B", None)
    assert locked == found[B1]


# ---- criteria 2 and 3: moved, then hidden with its new collection -------------------------------


@pytest.mark.parametrize("item", [B1, LOOSE])
async def test_reconcile_moves_a_collection_only_change(hold: HoldRig, item: str) -> None:
    revision = (await hold.rig.asset(item))[3]
    revisions = await hold.contents([item], ["asset_revisions"])
    evidence = await hold.rig.current_evidence(item)
    counted = {name: row[-1] for name, row in (await view(hold.rig)).items()}
    assert counted == {None: 1, "A": 2, "B": 2}
    hold.relist(item, "A")
    await hold.rig.reconcile()

    assert hold.connector.fetched == [item]
    assert (await hold.counts())["changed"] == 1
    assert await hold.stored_in(item) == await hold.collection_id("A")
    assert (await hold.rig.asset(item))[3] == revision
    assert await hold.contents([item], ["asset_revisions"]) == revisions
    assert await hold.rig.current_evidence(item) == evidence
    assert await hold.seen_by(item) == ALL
    counted = {name: row[-1] for name, row in (await view(hold.rig)).items()}
    assert counted == ({None: 1, "A": 3, "B": 1} if item == B1 else {"A": 3, "B": 2})
    await check(hold.rig)

    hold.forget_reads()
    await hold.rig.reconcile()
    assert hold.connector.fetched == []
    assert "changed" not in await hold.counts()


async def test_moved_item_is_hidden_when_its_collection_is_retired(hold: HoldRig) -> None:
    hold.relist(B1, "A")
    await hold.rig.reconcile()
    assert await hold.seen_by(B1) == ALL
    await hold.retire()
    assert await hold.seen_by(B1) == []


# ---- criterion 5: no collection named is no move ------------------------------------------------


async def test_listing_without_a_collection_is_not_fetched(hold: HoldRig) -> None:
    hold.relist(B1, None)
    for _ in range(2):
        await hold.rig.reconcile()
        assert hold.connector.fetched == []
        assert "changed" not in await hold.counts()
        assert await hold.stored_in(B1) == await hold.collection_id("B")


# ---- criterion 6: a sync that moves the item in between -----------------------------------------


async def test_concurrent_sync_move_wins(hold: HoldRig) -> None:
    hold.rig.backend.collection("C", "Collection C")
    hold.relist(B1, "A")
    path, revision = f"docs/{B1}.txt", (await hold.rig.current_revision(B1))[0]

    async def sync_moves() -> None:
        assert hold.connector.fetched == [B1]  # the reconcile read it, to move it to A
        await hold.report(Change("changed", B1, "to-c", path, revision, collection_id="C"))
        assert await hold.stored_in(B1) == await hold.collection_id("C")

    async def once_read(ext: str) -> None:
        if ext == B1:
            del hold.connector.hooks["permissions_read"]
            await sync_moves()

    hold.connector.hooks["permissions_read"] = once_read
    await hold.rig.reconcile()
    [counts] = [run[2] for run in await hold.rig.runs() if run[0] == "reconcile"]
    assert counts["skipped_concurrent"] == 1
    assert "changed" not in counts
    assert await hold.stored_in(B1) == await hold.collection_id("C")
    assert await hold.seen_by(B1) == ALL
