"""The parsers of the documented shapes, and the chain above an item (M06-14 criteria 2 to 6).

Synthetic: hand-written answers in the shapes of the vendor's public REST reference, with invented
ids; see ``builders``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from brain.connectors.confluencecloud import (
    Above,
    Chain,
    Holder,
    Page,
    Role,
    join_ancestors,
    parse_ancestors,
    parse_content_permissions,
    parse_group_members,
    parse_restriction_state,
    parse_role_assignments,
    parse_role_mode,
    parse_roles,
    parse_space_permissions,
    parse_users,
)
from brain.core.connector_api import PermissionUnknown
from tests.connectors.confluencecloud.builders import NOW

NEXT = {"next": "/wiki/api/v2/x?cursor=abc", "base": "https://site.example.test/wiki"}


def test_role_mode() -> None:
    assert parse_role_mode({"mode": "ROLES"}) == "ROLES"
    assert parse_role_mode({"mode": "ROLES_TRANSITION"}) == "ROLES_TRANSITION"


def test_space_permissions() -> None:
    page = parse_space_permissions(
        {
            "results": [
                {
                    "id": "1",
                    "principal": {"type": "group", "id": "g1"},
                    "operation": {"key": "read", "targetType": "space"},
                },
                {
                    "id": "2",
                    "principal": {"type": "robot", "id": "x"},
                    "operation": {"key": "read", "targetType": "page"},
                },
                {
                    "id": "3",
                    "principal": {"type": "user"},
                    "operation": {"key": "administer", "targetType": "space"},
                },
            ],
            "_links": NEXT,
        }
    )
    assert page.more
    assert [(e.holder.kind, e.holder.id, e.operation, e.target) for e in page.entries] == [
        ("group", "g1", "read", "space"),
        ("other", "x", "read", "page"),
        ("user", None, "administer", "space"),
    ]


def test_role_assignments_and_roles() -> None:
    page = parse_role_assignments(
        {
            "results": [
                {
                    "principal": {"principalType": "ACCESS_CLASS", "principalId": "a-class"},
                    "roleId": "r1",
                },
                {"principal": {"principalType": "user", "principalId": "u1"}, "roleId": "r1"},
            ],
            "_links": {},
        }
    )
    assert not page.more
    assert [(e.holder.kind, e.holder.id, e.role_id) for e in page.entries] == [
        ("access_class", "a-class", "r1"),
        ("other", "u1", "r1"),
    ]
    roles = parse_roles({"results": [{"id": "r1", "spacePermissions": ["read/space"]}]})
    assert roles.entries == (Role("r1", ("read/space",)),)


def test_restriction_state() -> None:
    for state in ("OPEN", "EDIT_RESTRICTED", "VIEW_RESTRICTED"):
        assert parse_restriction_state({"state": state}) == state


@pytest.mark.parametrize("payload", [{}, {"state": None}, {"state": "open"}, {"state": "X"}])
def test_restriction_state_unknown(payload: object) -> None:
    with pytest.raises(PermissionUnknown):
        parse_restriction_state(payload)


def _entry(operation: str, kind: object, ident: object) -> dict[str, Any]:
    principal = {"principalType": kind, "principalId": ident}
    return {"operation": operation, "principal": principal}


def test_content_permissions_keep_read_only() -> None:
    page = parse_content_permissions(
        {
            "results": [
                _entry("read", "user", "u1"),
                _entry("update", "user", "u2"),
                _entry("read", "group", "g1"),
                _entry("read", "app", "a1"),
            ],
            "_links": NEXT,
        }
    )
    assert page.more
    assert page.entries == (Holder("user", "u1"), Holder("group", "g1"), Holder("other", "a1"))
    with pytest.raises(PermissionUnknown):
        parse_content_permissions({"results": [_entry("purge", "user", "u1")]})


PARSERS: list[Callable[[object], object]] = [
    parse_role_mode,
    parse_space_permissions,
    parse_role_assignments,
    parse_roles,
    parse_restriction_state,
    parse_content_permissions,
    parse_ancestors,
    lambda payload: parse_group_members(payload, NOW),
    lambda payload: parse_users(payload, NOW),
]


@pytest.mark.parametrize("parser", PARSERS, ids=range(len(PARSERS)))
@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "results",
        {},
        {"results": None},
        {"results": {}},
        {"results": [None]},
        {"results": [], "_links": []},
    ],
    ids=repr,
)
def test_wrong_shapes_raise(parser: Callable[[object], object], payload: object) -> None:
    """A missing list is never an empty one."""
    if parser in (parse_role_mode, parse_restriction_state):
        payload = payload if not isinstance(payload, dict) else {}
    with pytest.raises(PermissionUnknown):
        parser(payload)


def test_group_members() -> None:
    def user(ident: str, **said: object) -> dict[str, object]:
        return {"type": "known", "accountId": ident, "accountType": "atlassian", **said}

    page = parse_group_members(
        {
            "results": [
                user("staff", isGuest=False),
                user("guest", isGuest=True, isExternalCollaborator=False),
                user("old-guest", isExternalCollaborator=True),
                user("unsaid"),
                user("odd", isGuest="false"),
                {"type": "anonymous"},
            ],
            "start": 0,
            "limit": 200,
            "size": 6,
            "_links": {},
        },
        NOW,
    )
    assert not page.more
    assert [(a.id, a.status, a.type, a.guest) for a in page.entries] == [
        ("staff", None, "atlassian", False),
        ("guest", None, "atlassian", True),
        ("old-guest", None, "atlassian", True),
        ("unsaid", None, "atlassian", None),
        ("odd", None, "atlassian", None),
    ]


@pytest.mark.parametrize(
    "paging",
    [
        {"size": 1, "limit": 1, "_links": {}},
        {"size": 0, "limit": 200, "_links": {}},
        {"limit": 200, "_links": {}},
        {"size": 1, "_links": {}},
        {"size": 1, "limit": 200, "_links": {"next": "/x"}},
    ],
    ids=str,
)
def test_group_members_that_may_go_on(paging: dict[str, object]) -> None:
    payload = {"results": [{"accountId": "u1"}], **paging}
    assert parse_group_members(payload, NOW).more


def test_users() -> None:
    found = parse_users(
        {
            "results": [
                {
                    "accountId": "u1",
                    "accountStatus": "active",
                    "accountType": "atlassian",
                    "isExternalCollaborator": False,
                    "publicName": "not read",
                    "email": "not-read@example.test",
                },
                {"accountId": "u2", "accountStatus": "closed"},
            ]
        },
        NOW,
    )
    assert [(a.id, a.status, a.type, a.guest) for a in found] == [
        ("u1", "active", "atlassian", False),
        ("u2", "closed", None, None),
    ]


# --- what stands above ----------------------------------------------------------------------------


def _answer(*entries: tuple[str, str], more: bool = False) -> Page[Above]:
    payload: dict[str, object] = {"results": [{"id": i, "type": t} for i, t in entries]}
    if more:
        payload["_links"] = NEXT
    return parse_ancestors(payload)


def test_chain_reaches_the_top_only_with_an_empty_answer() -> None:
    chain = join_ancestors(Chain(), _answer(("2", "folder"), ("3", "page")))
    assert not chain.reaches_top
    chain = join_ancestors(chain, _answer(("1", "database")))
    assert not chain.reaches_top
    chain = join_ancestors(chain, _answer())
    assert chain.reaches_top
    assert [(n.id, n.type) for n in chain.nodes] == [
        ("1", "database"),
        ("2", "folder"),
        ("3", "page"),
    ]
    with pytest.raises(PermissionUnknown):
        join_ancestors(chain, _answer())


def test_nothing_above() -> None:
    assert join_ancestors(Chain(), _answer()) == Chain((), True)


@pytest.mark.parametrize("kind", ["embed", "slide", "blogpost", "Page"])
def test_above_that_cannot_be_read(kind: str) -> None:
    with pytest.raises(PermissionUnknown):
        _answer(("1", kind))


def test_chain_refusals() -> None:
    chain = join_ancestors(Chain(), _answer(("2", "page")))
    for answer in (_answer(("2", "page")), _answer(more=True)):
        with pytest.raises(PermissionUnknown):
            join_ancestors(chain, answer)
    with pytest.raises(PermissionUnknown):
        join_ancestors(Chain(), _answer(("1", "page"), ("1", "page")))
    full = join_ancestors(Chain(), _answer(*[(str(i), "page") for i in range(1000)]))
    assert len(full.nodes) == 1000
    with pytest.raises(PermissionUnknown):
        join_ancestors(full, _answer(("x", "page")))
