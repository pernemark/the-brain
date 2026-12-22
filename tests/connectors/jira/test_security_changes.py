"""Permission rules end to end through ``CheckedConnector`` (M06-7 criterion 4). Synthetic.

Each sequence reads evidence before and after one change at the site. Every unsure case is unknown
or narrower, never wider.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from brain.connectors.jira.connector import JiraConnector
from brain.core.connector_api import (
    PUBLIC,
    CheckedConnector,
    ItemGone,
    ItemRef,
    PermissionUnknown,
    Registry,
    Source,
)

from .model import Model
from .server import group, source, user, values
from .site import LiveTransport, SiteReads, live, small_site

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ALPHA = {group("staff"), group("devs"), user("u-dan")}
BETA = {group("staff"), group("ops")}
ISSUE = ItemRef("20005", "ALPHA/ALPHA-5")
NOTE = ItemRef("comment:30005", "ALPHA/ALPHA-5/comment-30005")


class Site:
    def __init__(self) -> None:
        self.model: Model = small_site(lambda: NOW)
        self.transport: LiveTransport = live(self.model)
        registry = Registry()
        reads = SiteReads(self.model, lambda: NOW)
        registry.register("jira", lambda: JiraConnector(reads, lambda: NOW))
        self.connector: CheckedConnector = registry.get("jira")()
        self.source: Source = source(self.transport, *self.model.configured)

    async def read(self, ref: ItemRef) -> set[str]:
        found = values(await self.connector.permissions(self.source, ref))
        assert PUBLIC not in found
        return found


@pytest.fixture
def site() -> Site:
    return Site()


async def test_role_grant_and_revoke(site: Site) -> None:
    assert await site.read(ISSUE) == await site.read(NOTE) == ALPHA
    actors = site.model.projects["10000"]
    actors.role_users.append("u-fay")  # a user actor is dropped, never wider
    assert await site.read(ISSUE) == ALPHA
    actors.role_groups.append("leads")
    assert await site.read(ISSUE) == await site.read(NOTE) == ALPHA | {group("leads")}
    actors.role_groups.remove("leads")
    assert await site.read(ISSUE) == ALPHA
    actors.role_groups.clear()
    assert await site.read(NOTE) == {group("staff"), user("u-dan")}


async def test_level_set_and_cleared(site: Site) -> None:
    site.model.secure("20005", "100")
    narrowed = {group("devs"), user("u-dan")}
    assert await site.read(ISSUE) == await site.read(NOTE) == narrowed
    site.model.secure("20005", None)
    assert await site.read(ISSUE) == await site.read(NOTE) == ALPHA


async def test_comment_visibility_set_and_cleared(site: Site) -> None:
    site.model.restrict("20005", "30005", ("group", "staff"))
    assert await site.read(NOTE) == {group("staff")}
    assert await site.read(ISSUE) == ALPHA
    site.model.restrict("20005", "30005", None)
    assert await site.read(NOTE) == ALPHA


async def test_move_between_configured_projects(site: Site) -> None:
    site.model.move("20005", "10001", "BETA-3")
    moved = ItemRef("comment:30005", "BETA/BETA-3/comment-30005")
    assert await site.read(ISSUE) == await site.read(moved) == BETA
    assert await site.read(NOTE) == BETA  # the old key answers with the issue where it is now


async def test_move_to_an_unconfigured_project(site: Site) -> None:
    site.model.move("20005", "10002", "GAMMA-1")
    for ref in (ISSUE, NOTE):
        with pytest.raises(ItemGone):
            await site.connector.fetch(site.source, ref)
        with pytest.raises(PermissionUnknown):
            await site.connector.permissions(site.source, ref)


async def test_deactivate(site: Site) -> None:
    assert user("u-dan") in await site.read(ISSUE)
    site.model.active["u-dan"] = False
    assert await site.read(ISSUE) == ALPHA - {user("u-dan")}


async def test_group_rename(site: Site) -> None:
    site.model.rename_group("devs", "builders")
    assert await site.read(ISSUE) == (ALPHA - {group("devs")}) | {group("builders")}


async def test_comment_through_another_issues_path_is_refused(site: Site) -> None:
    wrong = ItemRef("comment:30005", "ALPHA/ALPHA-6/comment-30005")
    with pytest.raises((ItemGone, PermissionUnknown)):
        await site.connector.permissions(site.source, wrong)


async def test_a_holder_given_only_as_parameter_is_never_a_key(site: Site) -> None:
    space = site.model.projects["10000"]
    space.users.clear()
    before = await site.read(ISSUE)
    plain = {"id": 1, "holder": {"type": "user", "parameter": "u-fay"}}
    plain["permission"] = "BROWSE_PROJECTS"
    grants = site.model._grants

    def with_parameter(found: object) -> list[object]:
        return [*grants(found), plain]  # type: ignore[arg-type]

    site.model._grants = with_parameter  # type: ignore[assignment,method-assign]
    assert await site.read(ISSUE) == before == ALPHA - {user("u-dan")}
