"""Jira through the real sync and reconcile on PostgreSQL (M06-7 criteria 5 and 6). Synthetic.

Visibility is decided only through ``brain.permissions``."""

from __future__ import annotations

import asyncio

import pytest

from brain.connectors.jira.connector import factory
from brain.core import connector_api
from brain.core.connector_api import Registry

from .engine_support import SiteRig
from .server import auth, group, user
from .site import ALL_ITEMS, ISSUES, PROJECTS

pytestmark = pytest.mark.anyio

STAFF, DEVS, OPS, DAN = group("staff"), group("devs"), group("ops"), user("u-dan")
EVERYONE = (STAFF, DEVS, OPS, DAN, group("testers"), user("u-ann"), user("u-cat"), auth())
CHANGED = tuple(i for i in ALL_ITEMS if i not in PROJECTS)  # what ``changes`` lists
ALPHA_1 = ("20001", "comment:30001", "comment:30002")
ALPHA_5 = ("20005", "comment:30005")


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
    for number in range(60):  # two search pages, so a batch can be cut
        rig.model.add(str(40000 + number), "10001", f"BETA-{100 + number}")
    everything = set(CHANGED) | {str(40000 + n) for n in range(60)}
    stuck = asyncio.Event()

    async def hook(url: str) -> None:
        if "/search?" in url and "startAt=50" in url:  # inside the second batch
            stuck.set()
            await asyncio.Event().wait()

    rig.transport.hook = hook
    task = asyncio.create_task(rig.sync())
    await asyncio.wait_for(stuck.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    before = await _ids(rig)
    assert 0 < len(before) < len(everything)
    rig.transport.hook = None
    await rig.sync()
    assert await _ids(rig) == everything
    totals = await _totals(rig)
    assert totals == [len(everything)] * 3
    await rig.sync()
    assert await _totals(rig) == totals
    assert (await rig.runs())[-1][2]["replayed"] == len(everything)
    assert await rig.visible("21001", OPS)


async def test_new_revision(rig: SiteRig) -> None:
    await rig.sync()
    first = await rig.current_revision("20001")
    rig.model.edit("20001")
    await rig.sync()
    second = await rig.current_revision("20001")
    assert second != first
    assert [r[0] for r in await rig.revisions("20001")] == [first[0], second[0]]


async def test_skipped_have_reasons(rig: SiteRig) -> None:
    """D9: a malformed id is ``skipped`` in coverage with its reason."""
    rig.model.add("abc-1", "10000", "ALPHA-99")
    await rig.sync()
    await rig.reconcile()
    found = await rig.rows(
        "SELECT i.state, i.reason FROM coverage_items i JOIN assets a ON a.id = i.asset_id "
        "WHERE a.external_id LIKE 'invalid%%'"
    )
    assert found == [("skipped", "invalid_id")]


async def test_comments_over_bound(rig: SiteRig) -> None:
    await rig.sync()
    await rig.reconcile()
    rig.model.over_bound.add("20001")
    await rig.reconcile()
    assert (await rig.asset("20001"))[2] is False
    for ident in ("comment:30001", "comment:30002"):
        assert (await rig.asset(ident))[2] is True, ident


async def test_role_revoke_after_reconcile(rig: SiteRig) -> None:
    """D13: invisible in the reconcile that observed the revoke."""
    await rig.sync()
    await rig.reconcile()
    for ident in ALPHA_5:
        assert await rig.visible(ident, DEVS), ident
    rig.model.projects["10000"].role_groups.clear()
    await rig.reconcile()
    for ident in ("project:10000", "20001", *ALPHA_5):
        assert not await rig.visible(ident, DEVS), ident
        assert await rig.visible(ident, STAFF), ident
    assert await rig.visible("20005", DAN)


async def test_level_set_after_reconcile(rig: SiteRig) -> None:
    await rig.sync()
    await rig.reconcile()
    for ident in ALPHA_5:
        assert await rig.visible(ident, STAFF), ident
    rig.model.secure("20005", "100")
    await rig.reconcile()
    for ident in ALPHA_5:
        assert not await rig.visible(ident, STAFF), ident
        assert await rig.visible(ident, DEVS), ident


async def test_deleted_issue_deleted(rig: SiteRig) -> None:
    """Decision 3's proof for rule 17: reconcile deletes what the connector never reports."""
    await rig.sync()
    await rig.reconcile()
    rig.model.delete("20009")
    await rig.sync()
    assert (await rig.asset("20009"))[2] is False
    await rig.reconcile()
    for ident in ("20009", "comment:30009"):
        assert (await rig.asset(ident))[2] is True, ident
        assert not await rig.visible(ident, STAFF), ident


async def test_moved_out_deleted(rig: SiteRig) -> None:
    await rig.sync()
    await rig.reconcile()
    rig.model.move("20005", "10002", "GAMMA-1")
    await rig.reconcile()
    for ident in ALPHA_5:
        assert (await rig.asset(ident))[2] is True, ident
        assert not await rig.visible(ident, STAFF), ident


async def test_move_between_projects_without_update(rig: SiteRig) -> None:
    await rig.sync()
    await rig.reconcile()
    rig.model.move("20005", "10001", "BETA-9", stamp=False)
    await rig.reconcile()
    for ident in ALPHA_5:
        assert await rig.collection_of(ident) == "BETA", ident
        assert (await rig.asset(ident))[1].startswith("BETA/BETA-9"), ident
        assert await rig.visible(ident, OPS), ident  # the evidence was read again
        assert not await rig.visible(ident, DEVS), ident


@pytest.mark.parametrize("failing", ["project%20%3D%2010001", "/issue/21001/comment"])
async def test_listing_failure_deletes_nothing(rig: SiteRig, failing: str) -> None:
    await rig.sync()
    await rig.reconcile()
    before = await _ids(rig)
    rig.model.delete("20009")
    rig.transport.fail[failing] = 500
    with pytest.raises(Exception, match=r"."):
        await rig.reconcile()
    assert (await rig.runs())[-1][1] == "failed"
    assert await _ids(rig) == before


async def test_factory_hides_secured(rig: SiteRig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real ``connector.factory``, in a registry of its own (the engine asks
    ``connector_api.get``)."""
    registry = Registry()
    registry.register("jira", factory)
    monkeypatch.setattr(connector_api, "get", registry.get)
    await rig.sync()
    await rig.reconcile()
    assert await _ids(rig) == set(ALL_ITEMS)
    for ident in ("20004", "comment:30004"):
        assert await rig.current_evidence(ident) == ("unknown", [])
        assert not await rig.visible(ident, *EVERYONE), ident
    for ident in ISSUES:
        if ident == "20004":
            continue
        holder = OPS if ident.startswith("21") else STAFF
        assert await rig.visible(ident, holder), ident
        assert not await rig.visible(ident, auth()), ident
    public = await rig.rows("SELECT 1 FROM permission_evidence WHERE 'public' = ANY(principals)")
    assert public == []
