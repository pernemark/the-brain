"""The Jira REST payload parsers (M06-5 criterion 9).

Documentation checked before the parsers were written (named by title, never by host): the public
"Jira Server platform REST API reference", version 9.12, sections "api/2/permissionscheme" (Get
permission scheme, Get permission scheme grants: the Permission Grant and Permission Holder
schemas, the built-in holder types and the permission keys, ``BROWSE_PROJECTS`` among them),
"api/2/project/{projectIdOrKey}/role" (Get project role: the Project Role and Role Actor schemas)
and "api/2/issue" (Get comment: the Visibility schema, ``type`` one of ``group`` and ``role``).

Synthetic: the payloads under ``fixtures/`` and below are hand-written in those shapes with
invented names and the host ``jira.example.test``; nothing is recorded from an installation.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.connectors.jira import (
    NO_VISIBILITY,
    Actors,
    GroupVisibility,
    Holder,
    RoleRef,
    RoleVisibility,
    UserRef,
    map_access,
    parse_browse_grants,
    parse_comment_visibility,
    parse_role_actors,
    with_users,
)
from brain.core.connector_api import PermissionUnknown
from tests.connectors.jira.builders import (
    G,
    actors,
    at,
    comment,
    group,
    lookup,
    membership,
    principals,
    project,
    request,
    role_vis,
)
from tests.connectors.jira.cases import payloads

FIXTURES = Path(__file__).parent / "fixtures"
PARSERS = {
    "scheme": parse_browse_grants,
    "role": parse_role_actors,
    "comment": parse_comment_visibility,
}


def _load(name: str) -> object:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def _grant(holder: dict[str, object], permission: str = "BROWSE_PROJECTS") -> dict[str, object]:
    return {"permissions": [{"id": 1, "holder": holder, "permission": permission}]}


def _summary(holders: tuple[Holder, ...]) -> list[tuple[str, str | None, object]]:
    return [
        (h.type, h.parameter, None if h.user is None else (h.user.by, h.user.value, h.user.active))
        for h in holders
    ]


def test_documented_shapes() -> None:
    holders = parse_browse_grants(_load("permission_scheme.json"))
    assert _summary(holders) == [
        ("group", "synthetic-developers", None),
        ("projectRole", "10002", None),
        ("user", None, ("key", "JIRAUSER10001", True)),
        ("reporter", None, None),
        ("userCustomField", "customfield_10200", None),
        ("projectLead", None, None),
    ]
    role = parse_role_actors(_load("project_role.json"))
    assert type(role) is Actors
    assert role.role_id == "10002"
    assert tuple(role.groups) == ("synthetic-testers",)
    assert [(u.by, u.value) for u in role.users] == [("key", None)]  # not read: see the module
    assert role.unrecognised == 0
    assert parse_comment_visibility(_load("comment_role.json")) == RoleVisibility(
        None, "Synthetic Developers"
    )
    assert parse_comment_visibility(_load("comment_group.json")) == GroupVisibility(
        "synthetic-developers"
    )
    assert parse_comment_visibility(_load("comment_plain.json")) is NO_VISIBILITY


def test_other_permissions_ignored() -> None:
    for permission in (
        "ADMINISTER_PROJECTS",
        "BROWSE",
        "VIEW_READONLY_WORKFLOW",
        "VIEW_VOTERS_AND_WATCHERS",
        "SET_ISSUE_SECURITY",
        "browse_projects",
        "BROWSE_PROJECTS ",
    ):
        assert parse_browse_grants(_grant({"type": "anyone"}, permission)) == ()
    assert parse_browse_grants({"permissions": []}) == ()


@pytest.mark.parametrize(("label", "case"), payloads(), ids=[c[0] for c in payloads()])
def test_malformed_shapes_are_unknown(label: str, case: object) -> None:
    assert type(case) is list
    parser, payload = str(case[0]), case[1]
    with pytest.raises(PermissionUnknown) as caught:
        PARSERS[parser](payload)
    assert type(caught.value) is PermissionUnknown, label
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_unknown_holder_type_is_unrecognised() -> None:
    for kind in ("sd.customer.portal.only", "synthetic-new-type", "reporterWithCreatePermission"):
        assert parse_browse_grants(_grant({"type": kind, "parameter": "x"})) == (Holder(kind, "x"),)
    role = parse_role_actors({"id": 3, "actors": [{"type": "synthetic-other-actor", "name": "x"}]})
    assert role.unrecognised == 1
    assert tuple(role.users) == ()
    assert tuple(role.groups) == ()


def test_user_references_keep_key_or_name() -> None:
    by_key = parse_browse_grants(
        _grant({"type": "user", "parameter": "p", "user": {"key": "k-1", "name": "n-1"}})
    )
    assert by_key[0].user == UserRef("key", "k-1", None)
    by_name = parse_browse_grants(
        _grant({"type": "user", "parameter": "p", "user": {"name": "n-1", "active": True}})
    )
    assert by_name[0].user == UserRef("name", "n-1")
    for user in (None, {"displayName": "n-1"}, {"key": 5, "name": None}, {"key": "", "name": ""}):
        holder: dict[str, object] = {"type": "user", "parameter": "p"}
        if user is not None:
            holder["user"] = user
        parsed = parse_browse_grants(_grant(holder))
        assert parsed[0].user == UserRef("key", None)  # the parameter is never read as a key
    actor = {"type": "atlassian-user-role-actor", "name": "n-1", "displayName": "n-1"}
    assert tuple(parse_role_actors({"id": 1, "actors": [actor]}).users) == (UserRef("key", None),)


def test_absent_visibility_is_none_present_unknown_raises() -> None:
    assert parse_comment_visibility({"id": "1", "body": "x"}) is NO_VISIBILITY
    assert parse_comment_visibility(
        {"visibility": {"type": "role", "value": "R", "identifier": "9"}}
    ) == (RoleVisibility(None, "R"))
    visibility: object
    for visibility in (
        {"type": "user", "value": "x"},
        {"type": "Group", "value": "x"},
        {"type": None, "value": "x"},
        {"value": "x"},
        {},
        None,
        [],
    ):
        with pytest.raises(PermissionUnknown):
            parse_comment_visibility({"visibility": visibility})


def test_with_users_resolves_only_known_names() -> None:
    holders = (
        Holder("user", None, UserRef("name", "alias-1")),
        Holder("user", None, UserRef("name", "alias-2")),
        Holder("user", None, UserRef("name", "alias-3")),
        Holder("user", None, UserRef("key", "alias-1")),
        Holder("group", "g"),
    )
    users = [lookup("alias-1", "key-1", True, at(3)), lookup("alias-3", None, None, at(4))]
    resolved = with_users(holders, users)
    assert type(resolved) is tuple
    refs = [h.user for h in resolved]
    assert refs[0] == UserRef("key", "key-1", True, at(3))
    assert refs[1] == UserRef("name", "alias-2")  # not in the lookup: stays unresolved
    assert refs[2] == UserRef("key", None, None, at(4))  # no key: unresolved
    assert refs[3] == UserRef("key", "alias-1")  # a key is never looked up as a name
    assert refs[4] is None
    actors = Actors("1", (UserRef("name", "alias-1"),), ("g",))
    out = with_users(actors, users)
    assert type(out) is Actors
    assert tuple(out.users) == (UserRef("key", "key-1", True, at(3)),)
    with pytest.raises(PermissionUnknown):
        with_users(holders, [lookup("alias-1", "k"), lookup("alias-1", "k")])
    with pytest.raises(PermissionUnknown):
        with_users(holders, [lookup("alias-1", 5)])  # type: ignore[arg-type]


# --- M06-6 criterion 14: hardening of M06-5 ----------------------------------------------------


def test_role_name_exact_case() -> None:
    """(c) A visibility role name resolves only by exact case: ``Dev`` is not ``dev``."""
    names = [RoleRef("R1", "Dev"), RoleRef("R2", "dev")]
    roles = [actors("R1", [], ["exact"]), actors("R2", [], ["folded"])]
    memberships = [membership("exact", []), membership("folded", [])]

    def mapped_for(name: str) -> set[str]:
        value = request(
            project(group("exact"), group("folded"), roles=names),
            comment_value=comment(role_vis(name=name)),
            roles=roles,
            memberships=memberships,
        )
        return principals(map_access(value))

    assert mapped_for("Dev") == {G("exact")}
    assert mapped_for("dev") == {G("folded")}
    assert mapped_for("DEV") == set()
    assert parse_comment_visibility({"visibility": {"type": "role", "value": "Dev"}}) == (
        RoleVisibility(None, "Dev")
    )


def test_empty_visibility_value() -> None:
    """(e) A visibility with an empty ``value`` raises; it is never read as no visibility."""
    for kind in ("group", "role"):
        value: object
        for value in ("", None, 5, [], {}):
            with pytest.raises(PermissionUnknown):
                parse_comment_visibility({"visibility": {"type": kind, "value": value}})


def test_malformed_lookup_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """(f) ``with_users`` given a malformed lookup raises ``PermissionUnknown`` only."""
    holders = (Holder("user", None, UserRef("name", "alias-1")),)
    bad_lookups: list[object] = [
        [lookup("alias-1", 5)],  # type: ignore[arg-type]
        [lookup(5, "k")],  # type: ignore[arg-type]
        [lookup("alias-1", "k", "yes")],  # type: ignore[arg-type]
        ["alias-1"],
        [None],
        [{"name": "alias-1", "key": "k"}],
        None,
        5,
    ]
    for bad in bad_lookups:
        with pytest.raises(PermissionUnknown) as raised:
            with_users(holders, bad)  # type: ignore[call-overload]
        assert type(raised.value) is PermissionUnknown
        assert raised.value.__cause__ is None
        assert raised.value.__context__ is None
    # Past the shape checks, any other failure is still PermissionUnknown, unchained.
    from brain.connectors.jira import payload_policy

    def broken(*_: object) -> object:
        raise TypeError("JIRA-CANARY-91")

    with monkeypatch.context() as patched:
        patched.setattr(payload_policy, "_with_users", broken)
        with pytest.raises(PermissionUnknown) as raised:
            with_users(holders, [])
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert "JIRA-CANARY" not in str(raised.value)
    # A reference whose name is not a string is never looked up: it stays unresolved.
    weird = (Holder("user", None, UserRef("name", ["alias-1"])),)  # type: ignore[arg-type]
    assert with_users(weird, [lookup("alias-1", "k")]) == weird
