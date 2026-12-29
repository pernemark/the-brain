"""What a change at the site does to who sees what, through the real sync and reconcile on
PostgreSQL (M06-13 criteria 2 and 3). Synthetic.

Visibility is decided only through ``brain.permissions``.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from brain.connectors.jiracloud.errors import JiraCloudConfigError

from .engine_support import SiteRig
from .site import G, Space, U, group_holder, user_holder

pytestmark = pytest.mark.anyio

STAFF, DEVS, DAN = G("g-staff"), G("g-devs"), U("100000:dan")
LEADS, TESTERS = G("g-leads"), G("g-testers")
ALPHA_ITEMS = ("project:10000", "20001", "20002", "20003", "comment:30001")
SECURED = ("20004", "comment:30004")


async def _pass(rig: SiteRig) -> None:
    """One sync and one reconcile, as the schedule runs them."""
    await rig.sync()
    await rig.reconcile()


# What three people hold: their account and their groups.
BOB = (U("100000:bob"), STAFF)
ANN = (U("100000:ann"), DEVS, TESTERS)
CAT = (U("100000:cat"), STAFF, TESTERS)


async def _sees(rig: SiteRig, item: str, *people: tuple[str, ...]) -> list[bool]:
    return [await rig.visible(item, *holds) for holds in people]


def _touch(rig: SiteRig, iid: str) -> None:
    rig.model.issues[iid].updated = "2026-03-01T10:00:00.000+0000"


async def test_a_role_given_and_taken_away(rig: SiteRig) -> None:
    rig.model.groups["g-leads"] = ["100000:bob"]
    await _pass(rig)
    assert not await rig.visible("20001", LEADS)
    actors = rig.model.projects["10000"].roles["10100"]
    actors.append({"type": "atlassian-group-role-actor", "actorGroup": {"groupId": "g-leads"}})
    await _pass(rig)
    for item in (*ALPHA_ITEMS, "comment:30003"):
        assert await rig.visible(item, LEADS)
    assert not await rig.visible("21001", LEADS)
    actors.pop()
    await _pass(rig)
    for item in (*ALPHA_ITEMS, "comment:30003"):
        assert not await rig.visible(item, LEADS)
    assert await rig.visible("20001", DEVS)


async def test_a_security_level_set_changed_and_cleared(rig: SiteRig) -> None:
    rig.model.projects["10000"].levels["11001"] = [user_holder("100000:cat")]
    await _pass(rig)
    assert await _sees(rig, "20001", BOB, ANN, CAT) == [True, True, True]
    for level, expected in (
        ("11000", [False, True, False]),
        ("11001", [False, False, True]),
        (None, [True, True, True]),
    ):
        rig.model.issues["20001"].level = level
        _touch(rig, "20001")
        await _pass(rig)
        for item in ("20001", "comment:30001"):
            assert await _sees(rig, item, BOB, ANN, CAT) == expected


async def test_the_members_of_a_level_changed(rig: SiteRig) -> None:
    await _pass(rig)
    rig.model.projects["10000"].levels["11000"] = [user_holder("100000:bob")]
    await _pass(rig)
    for item in SECURED:
        assert await _sees(rig, item, ANN, (DAN,), BOB) == [False, False, True]


async def test_a_comment_restricted(rig: SiteRig) -> None:
    await _pass(rig)
    assert await _sees(rig, "comment:30001", BOB, CAT) == [True, True]
    visibility = {"type": "group", "identifier": "g-testers", "value": "n"}
    rig.model.issues["20001"].comments["30001"].visibility = visibility
    _touch(rig, "20001")
    await _pass(rig)
    assert await _sees(rig, "comment:30001", BOB, ANN, CAT) == [False, True, True]
    assert await rig.visible("20001", STAFF)


async def test_an_issue_moved_to_another_configured_project(rig: SiteRig) -> None:
    await _pass(rig)
    issue = rig.model.issues["20003"]
    issue.pid, issue.key = "10001", "BETA-3"
    _touch(rig, "20003")
    await _pass(rig)
    for item in ("20003", "comment:30003"):
        assert (await rig.asset(item))[1].startswith("BETA/")
    assert await _sees(rig, "20003", BOB, ANN) == [True, False]


async def test_an_issue_moved_to_a_project_that_is_not_configured(rig: SiteRig) -> None:
    rig.model.projects["10002"] = Space("GAMMA", [group_holder("g-staff")])
    await _pass(rig)
    assert await rig.visible("20003", STAFF)
    issue = rig.model.issues["20003"]
    issue.pid, issue.key = "10002", "GAMMA-1"
    _touch(rig, "20003")
    await _pass(rig)
    for item in ("20003", "comment:30003"):
        assert (await rig.asset(item))[2]  # deleted here
        for who in (STAFF, DEVS, DAN):
            assert not await rig.visible(item, who)


async def test_an_account_deactivated(rig: SiteRig) -> None:
    await _pass(rig)
    for item in ("20001", *SECURED):
        assert await rig.visible(item, DAN)
    rig.model.accounts["100000:dan"] = (False, "atlassian")
    await _pass(rig)
    for item in ("project:10000", "20001", *SECURED):
        assert not await rig.visible(item, DAN)
        assert await rig.visible(item, DEVS)


async def test_a_group_renamed_changes_nothing(rig: SiteRig) -> None:
    await _pass(rig)
    before = {item: (await rig.evidence_rows(item))[-1][1] for item in ("20001", "20004")}
    space = rig.model.projects["10000"]
    for holder in (space.grants[0], space.levels["11000"][0]):
        holder["parameter"] = "another-name"
    await _pass(rig)
    for item, principals in before.items():
        assert (await rig.evidence_rows(item))[-1][1] == principals
    assert await rig.visible("20001", STAFF)
    assert await rig.visible("20004", DEVS)


async def test_a_group_deleted(rig: SiteRig) -> None:
    await _pass(rig)
    assert await rig.visible("21001", STAFF)
    del rig.model.groups["g-staff"]
    rig.model.projects["10000"].grants.pop(0)  # the site drops the deleted group's grants
    rig.model.projects["10001"].grants.clear()
    await _pass(rig)
    for item in (*ALPHA_ITEMS, "21001"):
        assert not await rig.visible(item, STAFF)
    assert await rig.visible("20001", DEVS)


async def test_a_project_that_becomes_team_managed_is_hidden(rig: SiteRig) -> None:
    """The source's configuration no longer holds, so both runs fail and no evidence is renewed:
    what was read before is visible only until its freshness window has passed."""
    await _pass(rig)
    before = await rig.evidence_rows("20001")
    rig.model.projects["10000"].more = {"style": "next-gen", "simplified": True}
    for run in (rig.sync, rig.reconcile):
        with pytest.raises(JiraCloudConfigError):
            await run()
        assert (await rig.runs())[-1][1] == "failed"
    assert await rig.evidence_rows("20001") == before
    for item in (*ALPHA_ITEMS, *SECURED):
        assert not await rig.visible(item, DEVS, later=timedelta(days=31))


async def test_the_right_to_read_the_members_of_a_level_lost(rig: SiteRig) -> None:
    await _pass(rig)
    for item in SECURED:
        assert await rig.visible(item, DEVS)
    rig.model.override["issuesecurityschemes/7/members"] = (403, {})
    await rig.reconcile()
    for item in SECURED:
        for who in (STAFF, DEVS, DAN):
            assert not await rig.visible(item, who)
    for item in ("project:10000", "20001", "20002", "20003", "comment:30001", "21001"):
        assert await rig.visible(item, STAFF)
