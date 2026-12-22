"""The restriction rules end to end through ``CheckedConnector`` (M06-3 criterion 4). Synthetic.

Each test reads evidence, changes one thing at the stateful site, and reads again. Every unsure
case is unknown or narrower, never wider.
"""

from __future__ import annotations

import logging

import pytest

from brain.connectors.confluence.connector import ConfluenceConnector
from brain.core.connector_api import CheckedConnector, ItemRef, PermissionUnknown, Registry

from .model import LiveTransport, Model, SiteReads, live, small_site
from .server import NOW, group, source, user

pytestmark = pytest.mark.anyio

EVERYONE = {group("staff"), group("devs"), group("leads"), user("u-dan")}
UNDER_M = ("1002", "1003", "att2001")


class Site:
    def __init__(self) -> None:
        self.model: Model = small_site()
        self.reads = SiteReads(lambda: NOW)
        self.transport: LiveTransport = live(self.model)
        registry = Registry()
        registry.register("confluence", lambda: ConfluenceConnector(self.reads, lambda: NOW))
        self.connector: CheckedConnector = registry.get("confluence")()

    async def evidence(self, ident: str) -> set[str]:
        given = source(self.transport, *self.model.configured)
        found = await self.connector.permissions(given, ItemRef(ident))
        return {p.value for p in found.principals}

    async def under_m(self) -> list[set[str]]:
        return [await self.evidence(ident) for ident in UNDER_M]

    async def unknown(self, ident: str) -> None:
        with pytest.raises(PermissionUnknown):
            await self.evidence(ident)


async def test_group_grant() -> None:
    site = Site()
    site.model.restrict("1002", users=["u-dan"])
    assert await site.under_m() == [{user("u-dan")}] * 3
    site.model.restrict("1002", users=["u-dan"], groups=["devs"])
    assert await site.under_m() == [{user("u-dan"), group("devs")}] * 3


async def test_user_grant() -> None:
    """Adding users to a restriction: each must also pass the space level."""
    site = Site()
    site.model.restrict("1002", groups=["devs"])
    assert await site.evidence("1002") == {group("devs")}
    site.model.restrict("1002", users=["u-dan", "u-eve"], groups=["devs"])
    assert await site.under_m() == [{group("devs"), user("u-dan"), user("u-eve")}] * 3
    # A user outside every space grant is added to the restriction and stays out.
    site.model.restrict("1002", users=["u-mallory"], groups=["devs"])
    assert await site.evidence("1002") == {group("devs")}


async def test_revoke() -> None:
    site = Site()
    site.model.restrict("1002", users=["u-dan"], groups=["devs"])
    assert await site.evidence("att2001") == {group("devs"), user("u-dan")}
    site.model.restrict("1002", users=["u-dan"])
    assert await site.under_m() == [{user("u-dan")}] * 3
    site.model.unrestrict("1002")
    assert await site.under_m() == [EVERYONE] * 3


async def test_inherit_from_a_grandparent() -> None:
    site = Site()
    assert await site.evidence("att2001") == EVERYONE
    site.model.restrict("1001", groups=["leads"])
    for ident in ("1001", "1002", "1003", "att2001", "att2002"):
        assert await site.evidence(ident) == {group("leads")}, ident
    assert await site.evidence("1005") == EVERYONE


async def test_move_under_and_out_of_a_restricted_parent() -> None:
    site = Site()
    site.model.restrict("1002", users=["u-dan"])
    assert await site.evidence("1005") == EVERYONE
    site.model.move("1005", parent="1002")
    assert await site.evidence("1005") == {user("u-dan")}
    site.model.move("1005")
    assert await site.evidence("1005") == EVERYONE


async def test_deactivate() -> None:
    site = Site()
    site.model.restrict("1002", users=["u-dan", "u-eve"])
    assert await site.evidence("1002") == {user("u-dan"), user("u-eve")}
    site.reads.active["u-eve"] = False
    assert await site.under_m() == [{user("u-dan")}] * 3


async def test_group_rename() -> None:
    site = Site()
    site.model.restrict("1002", groups=["devs"])
    assert await site.evidence("1002") == {group("devs")}
    site.model.rename_group("devs", "builders")
    for key in site.model.spaces:
        site.reads.groups[key] = ["staff", "builders", "leads"]
    assert await site.under_m() == [{group("builders")}] * 3


async def test_a_second_restriction_page_alone_is_never_unrestricted() -> None:
    """Security note 1."""
    site = Site()
    assert await site.evidence("1003") == EVERYONE
    site.model.restrict("1002", start=25)  # an empty later page looks like "no restriction"
    await site.unknown("1002")
    await site.unknown("1003")


async def test_a_paged_restriction_listing_never_widens() -> None:
    site = Site()
    site.model.restrict(
        "1002", groups=["devs"], _links={"next": "https://elsewhere.example.test/2"}
    )
    assert await site.evidence("1002") == {group("devs")}


async def test_a_failing_user_state_read_is_never_fresh() -> None:
    """Security note 2: unknown, not older states under a newer read time."""
    site = Site()
    site.model.restrict("1002", users=["u-dan"])
    assert await site.evidence("1002") == {user("u-dan")}
    site.reads.states_fail = True
    await site.unknown("1002")


async def test_a_missing_ancestor_chain_is_never_wider() -> None:
    """Security note 3."""
    site = Site()
    site.model.restrict("1001", groups=["leads"])
    assert await site.evidence("1003") == {group("leads")}
    site.model.no_chain.add("1003")
    await site.unknown("1003")
    site.model.no_chain.clear()
    site.transport.fail["/content/1001/restriction/"] = 404  # an ancestor's restriction is gone
    await site.unknown("1003")


async def test_a_membership_listing_cut_short_only_narrows() -> None:
    site = Site()
    site.model.restrict("1002", users=["u-dan", "u-eve"])
    assert await site.evidence("1002") == {user("u-dan"), user("u-eve")}
    site.model.cut.add("staff")
    assert await site.evidence("1002") == {user("u-dan")}


async def test_a_group_never_read_is_membership_unknown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    site = Site()
    site.model.restrict("1002", users=["u-dan"], groups=[".."])
    caplog.set_level(logging.DEBUG, "brain.connectors.confluence")
    assert await site.evidence("1002") == {user("u-dan")}
    reasons = [r.fields["reasons"] for r in caplog.records if r.message == "confluence permissions"]  # type: ignore[attr-defined]
    assert reasons[-1]["membership_unknown"] == 1
