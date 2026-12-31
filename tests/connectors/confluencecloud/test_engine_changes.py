"""What a change at the site does to who sees what, through the real sync and reconcile on
PostgreSQL (M06-16 criteria 2 and 3). Synthetic.

Visibility is decided only through ``brain.permissions``.
"""

from __future__ import annotations

from typing import Any

import pytest

from .engine_support import SiteRig
from .server import group, user

pytestmark = pytest.mark.anyio

STAFF, LEADS = group("staff"), group("leads")
ANN, BOB, CAT, DAN = user("u-ann"), user("u-bob"), user("u-cat"), user("u-dan")
PAGES = ("10", "11", "12", "13")
ITEMS = (*PAGES, "blog20", "att30")


async def _pass(rig: SiteRig) -> None:
    """One sync and one reconcile, as the schedule runs them."""
    await rig.sync()
    await rig.reconcile()


async def _sees(rig: SiteRig, item: str) -> list[bool]:
    """What these three see: ``u-bob`` (of ``staff``), ``u-cat`` (of ``staff`` and ``leads``) and
    ``u-dan`` (of ``leads``), each holding their account and groups."""
    people = ((BOB, STAFF), (CAT, STAFF, LEADS), (DAN, LEADS))
    return [await rig.visible(item, *holds) for holds in people]


def _restrict(rig: SiteRig, ident: str, *readers: str) -> None:
    node = rig.cloud.model.nodes[ident]
    node.state = "VIEW_RESTRICTED" if readers else "OPEN"
    node.readers = [("group", name) for name in readers]


@pytest.mark.parametrize("mode", ["PRE_ROLES", "ROLES"])
async def test_a_space_opened_and_closed_for_a_group(rig: SiteRig, mode: str) -> None:
    rig.cloud.model.mode = mode
    await _pass(rig)
    for item in ITEMS:
        assert await _sees(rig, item) == [True, True, False]
    rig.cloud.model.grants.append(("group", "leads"))
    await _pass(rig)
    for item in ITEMS:
        assert await _sees(rig, item) == [True, True, True]
    rig.cloud.model.grants.remove(("group", "leads"))
    await _pass(rig)
    for item in ITEMS:
        assert await _sees(rig, item) == [True, True, False]


async def test_a_page_restricted_and_opened_and_its_attachment_follows(rig: SiteRig) -> None:
    await _pass(rig)
    _restrict(rig, "10", "leads")
    await _pass(rig)
    for item in ("10", "11", "att30"):
        assert await _sees(rig, item) == [False, True, False]  # 11 is below 10
    for item in ("12", "blog20"):
        assert await _sees(rig, item) == [True, True, False]
    _restrict(rig, "10")
    await _pass(rig)
    for item in ("10", "11", "att30"):
        assert await _sees(rig, item) == [True, True, False]


async def test_a_folder_above_restricted(rig: SiteRig) -> None:
    await _pass(rig)
    _restrict(rig, "5", "leads")
    await _pass(rig)
    for item in ("10", "11", "att30"):
        assert await _sees(rig, item) == [False, True, False]
    assert await _sees(rig, "12") == [True, True, False]
    _restrict(rig, "5")
    await _pass(rig)
    for item in ("10", "11", "att30"):
        assert await _sees(rig, item) == [True, True, False]


async def test_a_page_moved_below_a_restricted_one_and_out(rig: SiteRig) -> None:
    _restrict(rig, "13", "leads")
    await _pass(rig)
    assert await _sees(rig, "12") == [True, True, False]
    rig.cloud.model.nodes["12"].parent = "13"  # no new version
    await rig.reconcile()
    assert await _sees(rig, "12") == [False, True, False]
    rig.cloud.model.nodes["12"].parent = None
    await rig.reconcile()
    assert await _sees(rig, "12") == [True, True, False]


async def test_an_account_deactivated(rig: SiteRig) -> None:
    await _pass(rig)
    for item in ITEMS:
        assert await rig.visible(item, ANN)
    rig.cloud.model.users["u-ann"]["status"] = "inactive"
    await _pass(rig)
    for item in ITEMS:
        assert not await rig.visible(item, ANN)
        assert await rig.visible(item, STAFF)


async def test_a_group_renamed_changes_nothing(rig: SiteRig) -> None:
    """A group is named by its id; the name that an answer shows beside it is not read."""
    name = ["before"]

    def named(path: str, query: dict[str, str], body: Any) -> Any:
        if path.endswith("/permissions") and "/spaces/" in path:
            for entry in body["results"]:
                entry["principal"]["name"] = name[0]
        return body

    rig.cloud.tamper = named
    await _pass(rig)
    before = {item: (await rig.evidence_rows(item))[-1][1] for item in ITEMS}
    name[0] = "after"
    await _pass(rig)
    for item, principals in before.items():
        assert (await rig.evidence_rows(item))[-1][1] == principals
        assert await rig.visible(item, STAFF)


async def test_a_site_in_transition_is_hidden_until_it_has_changed_over(rig: SiteRig) -> None:
    await _pass(rig)
    rig.cloud.model.mode = "ROLES_TRANSITION"
    await _pass(rig)
    for item in ITEMS:
        assert await _sees(rig, item) == [False, False, False]
        assert not await rig.visible(item, ANN)
    rig.cloud.model.mode = "ROLES"
    await _pass(rig)
    for item in ITEMS:
        assert await _sees(rig, item) == [True, True, False]
        assert await rig.visible(item, ANN)


@pytest.mark.parametrize("ident", ["12", "10"])
async def test_a_restriction_that_leaves_the_connector_out(rig: SiteRig, ident: str) -> None:
    """Criterion 3: what the account is not let in to goes at the next reconcile, with what hangs
    on it, and comes back when the account is let in."""
    gone = ("12",) if ident == "12" else ("10", "11", "att30")
    rig.cloud.enforce = True
    await _pass(rig)
    _restrict(rig, ident, "leads")
    await rig.reconcile()
    for item in ITEMS:
        assert (await rig.asset(item))[2] is (item in gone), item
        assert await rig.visible(item, CAT, STAFF, LEADS) is (item not in gone), item
    rig.cloud.model.nodes[ident].readers.append(("user", "u-bot"))
    await rig.reconcile()
    for item in gone:
        assert not (await rig.asset(item))[2]
        assert await _sees(rig, item) == [False, True, False]
