"""The parsers of the documented Jira Cloud shapes (M06-11 criterion 5).

Synthetic: hand-written payloads with made-up ids, ``.test`` hosts. The shapes follow the pages of
the public "Jira Cloud platform REST API" reference titled "Get permission scheme" (and the "Holder
object" of "Get all permission schemes"), "Get issue security level members by issue security
scheme", "Get project role for project", "Get users from groups", "Get user" and "Get comment".
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.jiracloud import (
    NO_VISIBILITY,
    GroupVisibility,
    Membership,
    RoleVisibility,
    UserRef,
    map_access,
    parse_browse_grants,
    parse_comment_visibility,
    parse_group_members,
    parse_level_members,
    parse_role_actors,
    parse_user,
)
from brain.core.connector_api import PermissionUnknown
from tests.connectors.jiracloud.builders import (
    AUTH,
    INSTANCE,
    A,
    G,
    U,
    at,
    decode,
    got,
    project,
    request,
)

GID = "0000aaaa-1111-4222-8333-444455556666"
OTHER = "0000aaaa-1111-4222-8333-444455557777"
ACC = "100000:aaaa1111-bbbb-2222"


def scheme(*holders: dict[str, Any], permission: str = "BROWSE_PROJECTS") -> dict[str, Any]:
    grants = [{"id": n, "holder": h, "permission": permission} for n, h in enumerate(holders)]
    return {"id": 1, "name": "Synthetic scheme", "permissions": grants}


def browse(*holders: dict[str, Any], **kwargs: Any) -> set[str]:
    parsed = parse_browse_grants(scheme(*holders, **kwargs))
    return got(request(project(*parsed), kind="project"))


def account(ident: str | None = ACC, **more: Any) -> dict[str, Any]:
    found = {"accountType": "atlassian", "active": True, "displayName": "Synthetic Person"}
    if ident is not None:
        found["accountId"] = ident
    return found | {"emailAddress": "synthetic@example.test"} | more


def group(value: str | None = GID, name: str = "Synthetic team", **more: Any) -> dict[str, Any]:
    found: dict[str, Any] = {"type": "group", "parameter": name, "expand": "group"}
    if value is not None:
        found["value"] = value
    return found | more


def test_documented_holders() -> None:
    assert browse(group()) == {G(GID)}
    assert browse(group(group={"groupId": GID, "name": "Synthetic team"})) == {G(GID)}
    assert browse({"type": "anyone"}) == {AUTH}
    assert browse({"type": "applicationRole"}) == {AUTH}
    keyed = {"type": "applicationRole", "parameter": "app-key", "value": "app-key"}
    assert browse(keyed) == {A("app-key")}
    named = {"type": "user", "parameter": ACC, "value": ACC, "user": account()}
    assert browse(named) == {U(ACC)}


UNREAD: tuple[object, ...] = (
    {},
    {"key": None},
    {"name": "Synthetic application", "defaultGroups": []},
    None,
)


@pytest.mark.parametrize("found", UNREAD, ids=range(len(UNREAD)))
@pytest.mark.parametrize("value", [None, "app-key"])
def test_an_application_object_without_a_key_names_nobody(found: object, value: str | None) -> None:
    """M06-12 decision 11: never "every signed-in user", and never the named application."""
    holder: dict[str, Any] = {"type": "applicationRole", "applicationRole": found}
    if value is not None:
        holder |= {"value": value, "parameter": value}
    parsed = parse_browse_grants(scheme(holder))
    result = map_access(request(project(*parsed), kind="project"))
    assert not result.evidence.principals
    assert not result.exact


def test_an_application_object_with_the_key_of_the_value_is_that_application() -> None:
    holder = {"type": "applicationRole", "value": "app-key", "applicationRole": {"key": "app-key"}}
    assert browse(holder) == {A("app-key")}


@pytest.mark.parametrize("found", [[], "app-key", 1])
def test_an_application_object_of_another_shape_raises(found: object) -> None:
    with pytest.raises(PermissionUnknown):
        parse_browse_grants(scheme({"type": "applicationRole", "applicationRole": found}))


@pytest.mark.parametrize(
    "holder",
    [
        {"type": "group", "group": {"name": "Synthetic team"}},
        {"type": "projectRole", "projectRole": {}},
        {"type": "userCustomField", "field": {}},
        {"type": "groupCustomField", "field": {}},
        {"type": "user", "user": {}},
    ],
    ids=range(5),
)
def test_another_object_without_its_field_never_widens(holder: dict[str, Any]) -> None:
    parsed = parse_browse_grants(scheme(holder))
    result = map_access(request(project(*parsed), kind="project"))
    assert not result.evidence.principals


def test_only_browse_projects_is_kept() -> None:
    for permission in ("ADMINISTER_PROJECTS", "ADMINISTER", "BROWSE", "browse_projects"):
        assert parse_browse_grants(scheme(group(), permission=permission)) == ()


def test_two_groups_with_one_name_are_two_principals_and_a_rename_keeps_one() -> None:
    assert browse(group(GID, "Same"), group(OTHER, "Same")) == {G(GID), G(OTHER)}
    assert browse(group(GID, "Old name")) == browse(group(GID, "New name"))


@pytest.mark.parametrize(
    "holder",
    [
        group(None),
        {"type": "user", "parameter": ACC, "user": account()},
        {"type": "projectRole", "parameter": "10100"},
        {"type": "applicationRole", "parameter": "app-key"},
        {"type": "applicationRole", "applicationRole": {"key": "app-key"}},
        {"type": "anyone", "parameter": "x"},
        group(GID, group={"groupId": OTHER}),
        {"type": "user", "value": ACC, "user": account("100000:other")},
        {"type": "projectRole", "value": "10100", "projectRole": {"id": 10101}},
        {"type": "userCustomField", "value": "customfield_1", "field": {"id": "customfield_2"}},
        {"type": "applicationRole", "value": "k", "applicationRole": {"key": "other"}},
        group("unknown"),
        {"type": "user", "value": "unknown", "user": account("unknown")},
        {"type": "sd.customer.portal.only"},
    ],
    ids=range(14),
)
def test_a_holder_that_is_not_certain_grants_nobody(holder: dict[str, Any]) -> None:
    parsed = parse_browse_grants(scheme(holder))
    result = map_access(request(project(*parsed), kind="project"))
    assert not result.evidence.principals
    assert not result.exact


def test_ids_that_differ_in_case_and_escape() -> None:
    assert browse(group("Ab"), group("aB")) == {G("Ab"), G("aB")}
    odd = "1:a/b,c%d"
    (principal,) = browse(group(odd))
    assert principal.startswith(f"jiracloud:group/{INSTANCE}/1:")
    assert decode(principal.split("/", 2)[2]) == odd


def test_expanded_account_state_counts() -> None:
    for more in ({"active": False}, {"accountType": "app"}, {"accountType": "customer"}):
        assert browse({"type": "user", "value": ACC, "user": account(**more)}) == set()
    without = {"type": "user", "value": ACC}
    assert browse(without) == set()


def page(*members: tuple[Any, dict[str, Any]]) -> dict[str, Any]:
    values = [
        {"id": n, "issueSecurityLevelId": level, "holder": holder}
        for n, (level, holder) in enumerate(members)
    ]
    return {"startAt": 0, "maxResults": 100, "total": len(values), "isLast": True, "values": values}


def test_level_members_of_the_level_asked_for() -> None:
    members = parse_level_members(
        page(
            (10020, {"type": "user", "expand": "user", "user": account()}),
            (10020, group()),
            (10021, group(OTHER)),
            (10021, {"type": "assignee"}),
        ),
        "10020",
    )
    assert got(request(project(*members), kind="project")) == {G(GID), U(ACC)}
    assert [h.type for h in members] == ["user", "group"]
    lone = parse_level_members(page((1, {"type": "user", "parameter": ACC})), "1")
    assert lone[0].unusable
    two = {"type": "user", "value": ACC, "user": account("100000:other")}
    assert parse_level_members(page((1, two)), "1")[0].unusable


def test_role_actors() -> None:
    payload = {
        "id": 10360,
        "name": "Developers",
        "actors": [
            {
                "id": 1,
                "type": "atlassian-group-role-actor",
                "name": "Synthetic team",
                "actorGroup": {"name": "Synthetic team", "groupId": GID},
            },
            {"id": 2, "type": "atlassian-user-role-actor", "actorUser": {"accountId": ACC}},
            {"id": 3, "type": "atlassian-user-role-actor", "name": "Synthetic Person"},
            {"id": 4, "type": "atlassian-group-role-actor", "name": "Synthetic team"},
            {"id": 5, "type": "made-up-actor"},
        ],
    }
    parsed = parse_role_actors(payload)
    assert (parsed.role_id, parsed.groups, parsed.unrecognised) == ("10360", (GID,), 2)
    assert parsed.users == (UserRef(ACC), UserRef(None))


def test_comment_visibility() -> None:
    assert parse_comment_visibility({"id": "1", "body": "synthetic"}) is NO_VISIBILITY
    both = {"type": "group", "value": "Synthetic team", "identifier": GID}
    assert parse_comment_visibility({"visibility": both}) == GroupVisibility(GID)
    named = {"type": "group", "value": GID}
    assert parse_comment_visibility({"visibility": named}) == GroupVisibility(None)
    role = {"type": "role", "value": "Developers", "identifier": "Developers"}
    assert parse_comment_visibility({"visibility": role}) == RoleVisibility(None, "Developers")


def test_group_members_and_user() -> None:
    members = parse_group_members(
        {"isLast": True, "values": [account(), account("unknown"), account(None)]}
    )
    assert [m.value for m in members] == [ACC, "unknown", None]
    assert members[0] == UserRef(ACC, True, "atlassian")
    assert parse_user(account(accountType="app")) == UserRef(ACC, True, "app")
    assert parse_user({"accountId": ACC}) == UserRef(ACC, None, None)
    listing = Membership(GID, [m.value for m in members if m.value], True, at(1))
    assert listing.members == [ACC, "unknown"]


@pytest.mark.parametrize(
    ("parse", "payload"),
    [
        (parse_browse_grants, None),
        (parse_browse_grants, {}),
        (parse_browse_grants, {"permissions": {}}),
        (parse_browse_grants, {"permissions": [{"holder": {"type": "anyone"}}]}),
        (parse_browse_grants, {"permissions": [{"permission": "BROWSE_PROJECTS"}]}),
        (parse_browse_grants, scheme({"type": 1})),
        (parse_browse_grants, scheme({"type": "group", "value": 7})),
        (parse_browse_grants, scheme({"type": "group", "value": GID, "group": []})),
        (parse_role_actors, {"id": "1", "actors": []}),
        (parse_role_actors, {"id": 1}),
        (parse_role_actors, {"id": 1, "actors": [{}]}),
        (parse_comment_visibility, []),
        (parse_comment_visibility, {"visibility": None}),
        (parse_comment_visibility, {"visibility": {"type": "other", "value": "x"}}),
        (parse_comment_visibility, {"visibility": {"type": "role"}}),
        (parse_comment_visibility, {"visibility": {"type": "group", "identifier": 1}}),
        (parse_comment_visibility, {"visibility": {"type": "group", "more": 1}}),
        (parse_group_members, {}),
        (parse_group_members, {"values": [None]}),
        (parse_user, {"active": True}),
        (parse_user, []),
    ],
)
def test_malformed_shapes_are_unknown(parse: Any, payload: Any) -> None:
    with pytest.raises(PermissionUnknown):
        parse(payload)


def test_level_member_shapes_are_unknown() -> None:
    bad: list[Any] = [
        [],
        {},
        {"values": [{"holder": {"type": "anyone"}}]},
        {"values": [{"issueSecurityLevelId": 1}]},
        {"values": [{"issueSecurityLevelId": 1.5, "holder": {"type": "anyone"}}]},
    ]
    for payload in bad:
        with pytest.raises(PermissionUnknown):
            parse_level_members(payload, "1")
