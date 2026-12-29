"""The Confluence Cloud mapping: space, restrictions, guests and accounts (M06-14 criteria 3 to
5 and 7 to 9).

Synthetic: see ``builders``.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from brain.connectors.confluencecloud import (
    Account,
    Holder,
    Listing,
    Node,
    Role,
    RoleAssignment,
    Space,
    SpaceEntry,
)
from brain.core.connector_api import ItemGone, PermissionUnknown
from tests.connectors.confluencecloud.builders import (
    EDITOR_ONLY,
    LICENSED,
    NOW,
    VIEWER,
    access,
    account,
    emitted,
    group_id,
    members,
    node,
    roles,
    run,
    space,
    user_id,
)

# --- the space, before roles --------------------------------------------------------------------


def test_before_roles_users_and_groups() -> None:
    people = [account("u1")]
    assert emitted(access(space_value=space(("u1",)), accounts=people)) == {user_id("u1")}
    assert emitted(access(space_value=space(groups=("g1",)))) == {group_id("g1")}
    both = access(space_value=space(("u1",), ("g1",)), accounts=people)
    assert emitted(both) == {user_id("u1"), group_id("g1")}


def test_before_roles_only_read_on_space_counts() -> None:
    entries = [
        SpaceEntry(Holder("group", "g-page"), "read", "page"),
        SpaceEntry(Holder("group", "g-admin"), "administer", "space"),
        SpaceEntry(Holder("role", "r1"), "read", "space"),
        SpaceEntry(Holder("access_class", "all-licensed-users"), "read", "space"),
        SpaceEntry(Holder("group", "g-view"), "read", "space"),
    ]
    value = Space("global", "current", "PRE_ROLES", NOW, permissions=Listing(entries, True))
    assert emitted(access(space_value=value)) == {group_id("g-view")}


def test_before_roles_the_assignments_are_not_read() -> None:
    other = Listing([RoleAssignment(Holder("group", "g-other"), VIEWER)], True)
    value = replace(space(groups=("g1",)), assignments=other, roles=roles())
    assert emitted(access(space_value=value)) == {group_id("g1")}


# --- the space, with roles ----------------------------------------------------------------------


def _with_roles(*assignments: RoleAssignment, roles_value: Listing[Role] | None = None) -> Space:
    return Space(
        "collaboration",
        "current",
        "ROLES",
        NOW,
        assignments=Listing(assignments, True),
        roles=roles_value or roles(),
    )


def test_roles_need_exactly_read_space() -> None:
    value = _with_roles(
        RoleAssignment(Holder("group", "g-view"), VIEWER),
        RoleAssignment(Holder("group", "g-part"), EDITOR_ONLY),
        RoleAssignment(Holder("group", "g-gone"), "role-not-listed"),
    )
    result = run(access(space_value=value))
    assert set(result.evidence.principal_strings()) == {group_id("g-view")}
    assert dict(result.reasons) == {"entry_unknown": 1}


def test_roles_the_permissions_list_is_not_read() -> None:
    value = replace(
        _with_roles(RoleAssignment(Holder("group", "g1"), VIEWER)),
        permissions=Listing([SpaceEntry(Holder("group", "g-other"), "read", "space")], True),
    )
    assert emitted(access(space_value=value)) == {group_id("g1")}


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("all-licensed-users", {LICENSED}),
        ("authenticated-users", set()),
        ("all-product-admins", set()),
        ("jsm-project-admins", set()),
        ("anonymous-users", set()),
        ("licensed-users", set()),
        ("ALL-LICENSED-USERS", set()),
    ],
)
def test_access_classes(word: str, expected: set[str]) -> None:
    value = _with_roles(RoleAssignment(Holder("access_class", word), VIEWER))
    assert emitted(access(space_value=value)) == expected


def test_access_class_with_a_role_that_cannot_view() -> None:
    holder = Holder("access_class", "all-licensed-users")
    assert emitted(access(space_value=_with_roles(RoleAssignment(holder, EDITOR_ONLY)))) == set()


def test_duplicate_role_raises() -> None:
    twice = roles(Role(VIEWER, ()))
    with pytest.raises(PermissionUnknown):
        run(access(space_value=_with_roles(roles_value=twice)))


@pytest.mark.parametrize("mode", ["ROLES_TRANSITION", "roles", "NONE", "", None])
def test_other_modes_raise_with_both_systems_read(mode: str | None) -> None:
    value = replace(
        _with_roles(RoleAssignment(Holder("group", "g1"), VIEWER)),
        mode=mode,
        permissions=Listing([SpaceEntry(Holder("group", "g1"), "read", "space")], True),
    )
    with pytest.raises(PermissionUnknown):
        run(access(space_value=value))


@pytest.mark.parametrize(
    "value",
    [
        Space("global", "current", "PRE_ROLES", NOW),
        Space("global", "current", "ROLES", NOW, roles=roles()),
        Space("global", "current", "ROLES", NOW, assignments=Listing([], True)),
        space(complete=False),
        space(complete=False, mode="ROLES"),
    ],
    ids=["no permissions", "no assignments", "no roles", "cut empty", "cut empty roles"],
)
def test_unread_space_lists_raise(value: Space) -> None:
    with pytest.raises(PermissionUnknown):
        run(access(space_value=value))


def test_cut_space_list_keeps_what_was_read() -> None:
    result = run(access(space_value=space(groups=("g1",), complete=False)))
    assert set(result.evidence.principal_strings()) == {group_id("g1")}
    assert not result.exact


def test_complete_empty_space_list_lets_in_nobody() -> None:
    assert emitted(access(space_value=space())) == set()


# --- restrictions -------------------------------------------------------------------------------


def _restricted_tree(kinds: tuple[str, str, str]) -> set[str]:
    """Three levels above and on a page: g1 is in all, g2 in two, g3 in one."""
    above = [
        node("a1", kind=kinds[0], groups=("g1", "g2", "g3")),
        node("a2", kind=kinds[1], groups=("g1", "g2")),
    ]
    people = [account(u) for u in ("all", "two", "one")]
    lists = [
        members("g1", "all"),
        members("g2", "two"),
        members("g3", "one"),
    ]
    return emitted(
        access(
            node("p", kind="page", groups=("g1",)),
            above=above,
            space_value=space(groups=("g1", "g2", "g3")),
            memberships=lists,
            accounts=people,
        )
    )


@pytest.mark.parametrize(
    "kinds",
    [("folder", "page", ""), ("whiteboard", "database", ""), ("database", "folder", "")],
)
def test_three_levels(kinds: tuple[str, str, str]) -> None:
    assert _restricted_tree(kinds) == {group_id("g1")}


@pytest.mark.parametrize("kind", ["page", "folder", "whiteboard", "database"])
def test_restriction_above_holds_below(kind: str) -> None:
    value = access(
        above=[node("a", kind=kind, users=("u1",))],
        space_value=space(("u1", "u2")),
        accounts=[account("u1"), account("u2")],
    )
    assert emitted(value) == {user_id("u1")}


def test_restriction_on_the_page() -> None:
    value = access(
        node("p", users=("u2",)),
        space_value=space(("u1", "u2")),
        accounts=[account("u1"), account("u2")],
    )
    assert emitted(value) == {user_id("u2")}


def test_edit_restriction_changes_nothing() -> None:
    plain = access(space_value=space(groups=("g1",)))
    edit = access(
        node("p", state="EDIT_RESTRICTED"),
        above=[node("a", state="EDIT_RESTRICTED")],
        space_value=space(groups=("g1",)),
    )
    assert emitted(edit) == emitted(plain) == {group_id("g1")}
    named = node("p", groups=("g-other",), state="EDIT_RESTRICTED")
    assert emitted(access(named, space_value=space(groups=("g1",)))) == {group_id("g1")}


def test_empty_view_restriction_lets_in_nobody() -> None:
    for tree in ([node("a", users=())], []):
        content = node("p") if tree else node("p", users=())
        assert emitted(access(content, above=tree)) == set()


@pytest.mark.parametrize(
    "content",
    [
        node("p", state="VIEW_RESTRICTED"),
        node("p", users=(), complete=False),
        replace(node("p"), state=None),
        replace(node("p"), state="CLOSED"),
    ],
    ids=["readers not read", "cut and empty", "state unknown", "state not a word"],
)
def test_unknown_restriction_raises(content: Node) -> None:
    with pytest.raises(PermissionUnknown):
        run(access(content))
    with pytest.raises(PermissionUnknown):
        run(access(above=[replace(content, id="a")]))


def test_cut_restriction_list_only_narrows() -> None:
    value = access(node("p", groups=("g-all",), complete=False))
    result = run(value)
    assert set(result.evidence.principal_strings()) == {group_id("g-all")}
    assert not result.exact


def test_entry_that_names_nobody_keeps_the_level() -> None:
    readers = Listing([Holder("other", "x"), Holder("user", None)], True)
    content = replace(node("p", users=()), readers=readers)
    assert emitted(access(content, space_value=space(groups=("g1",)))) == set()


def test_an_access_class_in_a_restriction_counts_for_nothing() -> None:
    readers = Listing([Holder("access_class", "all-licensed-users")], True)
    content = replace(node("p", users=()), readers=readers)
    value = access(content, space_value=space(licensed=True, mode="ROLES"))
    assert emitted(value) == set()


# --- guests -------------------------------------------------------------------------------------


def test_guest_in_a_restriction_group_of_a_licensed_space() -> None:
    value = access(
        node("p", groups=("g1",)),
        space_value=space(licensed=True, mode="ROLES"),
        memberships=[members("g1", "guest", "staff")],
        accounts=[account("guest", guest=True), account("staff")],
    )
    assert emitted(value) == {user_id("staff")}


def test_group_named_by_the_space_as_well_is_given() -> None:
    value = access(
        node("p", groups=("g1",)),
        space_value=space(groups=("g1",), licensed=True, mode="ROLES"),
        memberships=[members("g1", "guest", "staff")],
        accounts=[account("guest", guest=True), account("staff")],
    )
    assert emitted(value) == {group_id("g1")}


def test_guest_named_in_restriction_of_a_licensed_space() -> None:
    value = access(
        node("p", users=("guest", "unknown-guest", "staff")),
        space_value=space(licensed=True, mode="ROLES"),
        accounts=[
            account("guest", guest=True),
            account("unknown-guest", guest=None),
            account("staff"),
        ],
    )
    result = run(value)
    assert set(result.evidence.principal_strings()) == {user_id("staff")}
    assert not result.exact


def test_guest_named_by_the_space_is_let_in() -> None:
    value = access(
        node("p", users=("guest",)),
        space_value=space(("guest",), licensed=True, mode="ROLES"),
        accounts=[account("guest", guest=True)],
    )
    assert emitted(value) == {user_id("guest")}


def test_licensed_only_without_restrictions() -> None:
    open_space = space(("staff", "guest"), licensed=True, mode="ROLES")
    people = [account("staff"), account("guest", guest=True)]
    # The licensed principal covers the listed non-guest; the guest is named by himself.
    assert emitted(access(space_value=open_space, accounts=people)) == {LICENSED, user_id("guest")}
    closed = access(node("p", groups=("g1",)), space_value=open_space, accounts=people)
    assert LICENSED not in emitted(closed)


# --- accounts and ids ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "said",
    [
        {"status": "inactive"},
        {"status": "closed"},
        {"status": "unknown"},
        {"status": None},
        {"status": "Active"},
        {"kind": "app"},
        {"kind": "customer"},
        {"kind": "unknown"},
        {"kind": ""},
        {"kind": None},
    ],
    ids=str,
)
def test_accounts_that_give_no_principal(said: dict[str, str | None]) -> None:
    person = account("u1", **said)  # type: ignore[arg-type]
    named_by_space = access(space_value=space(("u1",)), accounts=[person])
    named_by_restriction = access(
        node("p", users=("u1",)), space_value=space(("u1",)), accounts=[person]
    )
    by_group = access(
        node("p", groups=("g1",)),
        space_value=space(("u1",)),
        memberships=[members("g1", "u1")],
        accounts=[person],
    )
    for value in (named_by_space, named_by_restriction, by_group):
        assert emitted(value) == set()


def test_account_without_any_answer() -> None:
    result = run(access(space_value=space(("u1",))))
    assert result.evidence.principals == frozenset()
    assert dict(result.reasons) == {"account_state_unknown": 1}


@pytest.mark.parametrize(
    "other",
    [
        Account("u1", "inactive", None, None, NOW),
        Account("u1", None, "app", None, NOW),
    ],
)
def test_answers_that_disagree_narrow(other: Account) -> None:
    value = access(space_value=space(("u1",)), accounts=[account("u1"), other])
    assert emitted(value) == set()


def test_one_guest_flag_is_enough() -> None:
    value = access(
        node("p", users=("u1",)),
        space_value=space(licensed=True, mode="ROLES"),
        accounts=[account("u1"), account("u1", guest=True)],
    )
    assert emitted(value) == set()


def test_answers_complete_each_other() -> None:
    value = access(
        space_value=space(("u1",)),
        accounts=[
            account("u1", kind=None, guest=None),
            account("u1", status=None, guest=None),
        ],
    )
    assert emitted(value) == {user_id("u1")}


def test_ids_differing_in_case_are_different() -> None:
    value = access(
        node("p", users=("Abc",), groups=("Team",)),
        space_value=space(("abc",), ("team",)),
        accounts=[account("abc"), account("Abc")],
    )
    assert emitted(value) == set()


def test_never_public() -> None:
    anonymous = _with_roles(
        RoleAssignment(Holder("access_class", "anonymous-users"), VIEWER),
        RoleAssignment(Holder("group", "g1"), VIEWER),
    )
    assert emitted(access(space_value=anonymous)) == {group_id("g1")}


# --- statuses, times, bounds --------------------------------------------------------------------


@pytest.mark.parametrize("status", ["trashed", "deleted", "draft"])
def test_gone(status: str) -> None:
    with pytest.raises(ItemGone):
        run(access(status=status))
    with pytest.raises(ItemGone):
        run(access(attachment_status=status))


@pytest.mark.parametrize("status", ["archived", "historical", "CURRENT", "locked"])
def test_other_statuses_raise(status: str) -> None:
    for value in (access(status=status), access(attachment_status=status)):
        with pytest.raises(PermissionUnknown):
            run(value)


def test_attachment_has_the_evidence_of_its_holder() -> None:
    holder = node("p", groups=("g1",))
    value = space(groups=("g1", "g2"))
    assert emitted(access(holder, space_value=value, attachment_status="current")) == emitted(
        access(holder, space_value=value)
    )


@pytest.mark.parametrize(
    ("kind", "status"),
    [("personal", "current"), ("knowledge_base", "current"), ("global", "archived")],
)
def test_spaces_that_are_not_mapped(kind: str, status: str) -> None:
    with pytest.raises(PermissionUnknown):
        run(access(space_value=space(("u1",), kind=kind, status=status)))


def test_read_at_is_the_oldest_part() -> None:
    old = NOW - timedelta(hours=3)
    parts = [
        access(space_value=space(("u1",), read_at=old)),
        access(node("p", read_at=old)),
        access(above=[node("a", read_at=old)]),
        access(memberships=[members("g-all", read_at=old)]),
        access(accounts=[account("u1", read_at=old)]),
    ]
    for value in parts:
        assert run(value).evidence.read_at == old


def test_principal_bound() -> None:
    def of(count: int) -> object:
        return access(space_value=space(groups=[f"g{i}" for i in range(count)]))

    assert len(emitted(of(10_000))) == 10_000  # type: ignore[arg-type]
    with pytest.raises(PermissionUnknown):
        run(of(10_001))  # type: ignore[arg-type]


def test_member_of_an_emitted_group_is_not_repeated() -> None:
    value = access(
        space_value=space(("u1",), ("g1",)),
        memberships=[members("g1", "u1")],
        accounts=[account("u1")],
    )
    assert emitted(value) == {group_id("g1")}
