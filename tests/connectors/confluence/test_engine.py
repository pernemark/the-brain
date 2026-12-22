"""Confluence through the real sync and reconcile on PostgreSQL (M06-3 criteria 5 and 6).

Synthetic. Visibility is decided only through ``brain.permissions``."""

from __future__ import annotations

import asyncio

import pytest

from brain.connectors.confluence.connector import factory
from brain.core import connector_api
from brain.core.connector_api import Registry

from .engine_support import SiteRig
from .model import ALL_ITEMS
from .server import group, user

pytestmark = pytest.mark.anyio

STAFF, DEVS, DAN = group("staff"), group("devs"), user("u-dan")
UNDER_M = ("1002", "1003", "att2001")


async def _ids(rig: SiteRig) -> set[str]:
    found = await rig.rows("SELECT external_id FROM assets WHERE deleted_at IS NULL")
    return {row[0] for row in found}


async def _totals(rig: SiteRig) -> list[int]:
    found = []
    for table in ("assets", "asset_revisions", "asset_changes"):
        found.append(await rig.one(f"SELECT count(*) FROM {table}"))
    return found


async def test_backfill_and_restart(rig: SiteRig) -> None:
    """D8: a second sync, and one restarted after a cancelled batch, add no duplicate."""
    rig.model.change_page = 3
    stuck = asyncio.Event()
    calls = []

    async def hook(url: str) -> None:
        if "/rest/api/content/search" in url:
            calls.append(url)
            if len(calls) == 3:  # inside the third batch
                stuck.set()
                await asyncio.Event().wait()

    rig.transport.hook = hook
    task = asyncio.create_task(rig.sync())
    await asyncio.wait_for(stuck.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    before = await _ids(rig)
    assert 0 < len(before) < len(ALL_ITEMS)
    rig.transport.hook = None
    await rig.sync()
    assert await _ids(rig) == set(ALL_ITEMS)
    totals = await _totals(rig)
    assert totals == [len(ALL_ITEMS)] * 3
    await rig.sync()
    assert await _totals(rig) == totals
    assert (await rig.runs())[-1][2]["replayed"] == len(ALL_ITEMS)
    assert await rig.visible("att2101", STAFF)


async def test_new_version(rig: SiteRig) -> None:
    await rig.sync()
    rig.model.edit("1003")
    await rig.sync()
    assert await rig.current_revision("1003") == ("2", "fetched")
    assert [r[0] for r in await rig.revisions("1003")] == ["1", "2"]


async def test_skipped_have_reasons(rig: SiteRig) -> None:
    """D9: a malformed id is ``skipped`` in coverage with its reason."""
    rig.model.add("abc-1", "ALPHA")
    await rig.sync()
    await rig.reconcile()
    found = await rig.rows(
        "SELECT i.state, i.reason FROM coverage_items i JOIN assets a ON a.id = i.asset_id "
        "WHERE a.external_id LIKE 'invalid%%'"
    )
    assert found == [("skipped", "invalid_id")]


async def test_restriction_after_reconcile(rig: SiteRig) -> None:
    """D13: invisible in the reconcile that observed the restriction."""
    await rig.sync()
    await rig.reconcile()
    for ident in UNDER_M:
        assert await rig.visible(ident, STAFF), ident
    rig.model.restrict("1002", groups=["devs"])
    await rig.reconcile()
    for ident in UNDER_M:
        assert not await rig.visible(ident, STAFF), ident
        assert await rig.visible(ident, DEVS), ident
    assert await rig.visible("1001", STAFF)


async def test_trashed_page_deleted(rig: SiteRig) -> None:
    """Decision 3's proof for rule 17: reconcile deletes what the connector never reports."""
    await rig.sync()
    rig.model.trash("1005")
    await rig.sync()
    assert (await rig.asset("1005"))[2] is False
    await rig.reconcile()
    assert (await rig.asset("1005"))[2] is True
    assert not await rig.visible("1005", STAFF)


async def test_moved_out_deleted(rig: SiteRig) -> None:
    await rig.sync()
    rig.model.move("1005", space="GAMMA")
    await rig.reconcile()
    assert (await rig.asset("1005"))[2] is True
    assert not await rig.visible("1005", STAFF)


async def test_move_between_spaces_without_version(rig: SiteRig) -> None:
    rig.reads.groups["BETA"] = ["leads"]
    await rig.sync()
    await rig.reconcile()
    assert await rig.visible("1005", STAFF)
    rig.model.move("1005", space="BETA")
    await rig.reconcile()
    assert await rig.collection_of("1005") == "BETA"
    assert (await rig.asset("1005"))[1].startswith("BETA/")
    assert await rig.current_revision("1005") == ("1", "fetched")
    assert not await rig.visible("1005", STAFF)  # the evidence was read again
    assert await rig.visible("1005", group("leads"))


@pytest.mark.parametrize("failing", ["type%20%3D%20blogpost", "/space/BETA"])
async def test_listing_failure_deletes_nothing(rig: SiteRig, failing: str) -> None:
    await rig.sync()
    await rig.reconcile()
    rig.model.trash("1005")
    rig.transport.fail[failing] = 500
    with pytest.raises(Exception, match=r"."):
        await rig.reconcile()
    assert (await rig.runs())[-1][1] == "failed"
    assert await _ids(rig) == set(ALL_ITEMS)


async def test_factory_hides_everything(rig: SiteRig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real ``connector.factory``, in a registry of its own (the engine asks
    ``connector_api.get``): every item is recorded and covered, and none is visible."""
    registry = Registry()
    registry.register("confluence", factory)
    monkeypatch.setattr(connector_api, "get", registry.get)
    rig.model.restrict("1002", users=["u-dan"], groups=["devs"])
    await rig.sync()
    await rig.reconcile()
    assert await _ids(rig) == set(ALL_ITEMS)
    assert await rig.one("SELECT count(*) FROM coverage_items") == len(ALL_ITEMS)
    everything = (STAFF, DEVS, group("leads"), DAN)
    for ident in ALL_ITEMS:
        assert await rig.current_evidence(ident) == ("unknown", [])
        assert not await rig.visible(ident, *everything), ident
