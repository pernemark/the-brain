"""Statuses and errors of the four methods (M06-6 criterion 5). Synthetic site."""

from __future__ import annotations

import pytest

from brain.connectors.jira.access_model import Grants, Holder, SecurityLevel
from brain.connectors.jira.client import API_MAX_BYTES
from brain.connectors.jira.errors import JiraConfigError, JiraError, JiraTransient
from brain.core.connector_api import (
    ConnectorError,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionUnknown,
    RateLimited,
)
from brain.testing.fake_fetch import Exchange

from .server import (
    BASE_FIELDS,
    EXPAND,
    ISSUE_FIELDS,
    JSON,
    NOW,
    FakeSite,
    Reads,
    api,
    comment,
    connector,
    discover_jql,
    grant,
    issue,
    project,
    serve,
    source,
    status,
    user,
    values,
)

pytestmark = pytest.mark.anyio
ISSUE = ItemRef("20000", "ALPHA/ALPHA-1")
COMMENT = ItemRef("comment:30000", "ALPHA/ALPHA-1/comment-30000")
PROJECT = ItemRef("project:10000", "ALPHA")


def full_site() -> tuple[FakeSite, Reads]:
    """Every permission read happens: a role grant, a security level, a role visibility and
    unsound groups."""
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[issue("20000", "ALPHA-1", "10000", security={"id": "10100"})],
        comments={"20000": [comment("30000", visibility={"type": "role", "value": "Developers"})]},
        grants={
            "10000": [
                grant({"type": "group", "parameter": "Readers"}),
                grant({"type": "projectRole", "parameter": "10002"}),
            ]
        },
        levels={"10000": ["10100"]},
        role_list=[{"id": 10002, "name": "Developers"}, {"id": 10003, "name": "Admins"}],
        roles={
            ("10000", "10002"): {
                "id": 10002,
                "name": "Developers",
                "actors": [{"type": "atlassian-group-role-actor", "name": "Devs"}],
            }
        },
        groups={"readers": [{"key": "u1"}], "devs": [{"key": "u1"}], "team": [{"key": "u1"}]},
        users={"u1": {"key": "u1", "active": True}},
    )
    level = SecurityLevel("10100", Grants((Holder("group", "team"),), True, NOW))
    return site, Reads(levels={("10000", "10100"): level})


async def test_full_site_maps() -> None:
    site, reads = full_site()
    transport = serve(site)
    given = source(transport, "ALPHA")
    checked = connector(reads)
    # No group is in every level; u1 is listed in each, so only u1 is emitted.
    assert values(await checked.permissions(given, COMMENT)) == {user("u1")}
    assert values(await checked.permissions(given, ISSUE)) == {user("u1")}


ITEM_READ = api("issue", "20000", query=[("fields", ISSUE_FIELDS)])
PERM_ITEM_READ = api("issue", "20000", query=[("fields", BASE_FIELDS)])
SEARCH = api(
    "search",
    query=[
        ("jql", discover_jql("10000")),
        ("fields", ISSUE_FIELDS),
        ("startAt", "0"),
        ("maxResults", "50"),
    ],
)
CHANGES = api(
    "search",
    query=[
        ("jql", "project in (10000) ORDER BY updated ASC, key ASC"),
        ("fields", ISSUE_FIELDS),
        ("startAt", "0"),
        ("maxResults", "50"),
    ],
)
EXPECTED: dict[int, dict[str, type[Exception]]] = {
    400: {"discover": JiraError, "changes": JiraError, "fetch": JiraError},
    401: {"discover": JiraError, "changes": JiraError, "fetch": ItemDenied},
    403: {"discover": JiraError, "changes": JiraError, "fetch": ItemDenied},
    404: {"discover": JiraError, "changes": JiraError, "fetch": ItemGone},
    410: {"discover": JiraError, "changes": JiraError, "fetch": ItemGone},
    429: {"discover": RateLimited, "changes": RateLimited, "fetch": RateLimited},
    500: {"discover": JiraTransient, "changes": JiraTransient, "fetch": JiraTransient},
    503: {"discover": JiraTransient, "changes": JiraTransient, "fetch": JiraTransient},
}
# In permissions(): only the item's own read gives ItemGone or ItemDenied. A 429 with no valid
# Retry-After is the contract's RateLimited in every method (M06-10).
PERMISSIONS = {
    401: ItemDenied,
    403: ItemDenied,
    404: ItemGone,
    410: ItemGone,
    429: RateLimited,
}


@pytest.mark.parametrize("code", sorted(EXPECTED))
async def test_status_mapping(code: int) -> None:
    site, reads = full_site()
    transport = serve(site, status(SEARCH, code), status(CHANGES, code), status(ITEM_READ, code))
    given = source(transport, "ALPHA")
    checked = connector(reads)
    with pytest.raises(EXPECTED[code]["discover"]):
        await checked.discover(given)
    with pytest.raises(EXPECTED[code]["changes"]):
        await checked.changes(given, None)
    with pytest.raises(EXPECTED[code]["fetch"]):
        await checked.fetch(given, ISSUE)
    transport = serve(site, status(PERM_ITEM_READ, code))
    given = source(transport, "ALPHA")
    wanted = PERMISSIONS.get(code, PermissionUnknown)
    with pytest.raises(wanted) as caught:
        await connector(reads).permissions(given, ISSUE)
    assert type(caught.value) is wanted


async def test_project_statuses() -> None:
    """A configured project that is missing is a config error in discover; elsewhere the
    method's own error."""
    site, reads = full_site()
    transport = serve(site, status(api("project", "ALPHA"), 404))
    with pytest.raises(JiraConfigError):
        await connector(reads).discover(source(transport, "ALPHA"))
    transport = serve(site, status(api("project", "10000"), 403))
    given = source(transport, "ALPHA")
    with pytest.raises(ItemDenied):
        await connector(reads).permissions(given, PROJECT)
    with pytest.raises(PermissionUnknown):
        await connector(reads).permissions(given, ISSUE)
    with pytest.raises(ItemDenied):
        await connector(reads).fetch(given, PROJECT)


def _huge(url: str) -> Exchange:
    return Exchange("GET", url, 200, JSON, b"[" + b" " * API_MAX_BYTES + b"]", (), 100)


async def test_too_large_only_from_fetch() -> None:
    site, reads = full_site()
    transport = serve(site, _huge(ITEM_READ), _huge(SEARCH), _huge(PERM_ITEM_READ))
    given = source(transport, "ALPHA")
    with pytest.raises(ItemTooLarge):
        await connector(reads).fetch(given, ISSUE)
    with pytest.raises(JiraError):
        await connector(reads).discover(given)
    with pytest.raises(PermissionUnknown):
        await connector(reads).permissions(given, ISSUE)


async def test_errors_carry_no_text() -> None:
    site, reads = full_site()
    bad = Exchange("GET", SEARCH, 200, JSON, b'{"JIRA-CANARY-60": NaN}', (), 100)
    transport = serve(site, bad, status(PERM_ITEM_READ, 500), status(ITEM_READ, 403))
    given = source(transport, "ALPHA")
    raised: list[BaseException] = []
    for call in (
        connector(reads).discover(given),
        connector(reads).permissions(given, ISSUE),
        connector(reads).fetch(given, ISSUE),
        connector(reads).changes(given, None),  # the search is not served: a failed fetch
    ):
        with pytest.raises(ConnectorError) as caught:
            await call
        raised.append(caught.value)
    for error in raised:
        assert "JIRA-CANARY" not in str(error)
        assert "JIRA-CANARY" not in repr(error)
        assert error.__cause__ is None
        assert error.__suppress_context__ or error.__context__ is None


async def test_search_400_is_not_empty() -> None:
    site, reads = full_site()
    transport = serve(site, status(SEARCH, 400, media="application/json"))
    with pytest.raises(JiraError):
        await connector(reads).discover(source(transport, "ALPHA"))


@pytest.mark.parametrize("code", [401, 403])
async def test_denied_only_on_the_item_read(code: int) -> None:
    site, reads = full_site()
    others = {
        "scheme": api("project", "10000", "permissionscheme", query=[("expand", EXPAND)]),
        "security scheme": api("project", "10000", "issuesecuritylevelscheme"),
        "role": api("project", "10000", "role", "10002"),
        "roles list": api("role"),
        "members": api(
            "group",
            "member",
            query=[
                ("groupname", "team"),
                ("includeInactiveUsers", "false"),
                ("startAt", "0"),
                ("maxResults", "50"),
            ],
        ),
        "user": api("user", query=[("key", "u1")]),
        "issue of a comment": api("issue", "ALPHA-1", query=[("fields", BASE_FIELDS)]),
        "project of an issue": api("project", "10000"),
    }
    for name, url in others.items():
        transport = serve(site, status(url, code))
        with pytest.raises(PermissionUnknown):
            await connector(reads).permissions(source(transport, "ALPHA"), COMMENT)
        assert url in transport.urls_asked(), name
    comment_read = api("issue", "20000", "comment", "30000")
    transport = serve(site, status(comment_read, code))
    with pytest.raises(ItemDenied):
        await connector(reads).permissions(source(transport, "ALPHA"), COMMENT)
    transport = serve(site, status(PERM_ITEM_READ, code))
    with pytest.raises(ItemDenied):
        await connector(reads).permissions(source(transport, "ALPHA"), ISSUE)
