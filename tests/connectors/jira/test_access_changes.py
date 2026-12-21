"""Changes as sequences of inputs (M06-5 criterion 12, spec D13).

The mapping holds no state: each read maps only what it is given, so a change at the source shows
in the next evidence. Synthetic: invented groups and users, host ``jira.example.test``.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from tests.connectors.jira.builders import (
    G,
    U,
    actors,
    by_name,
    comment,
    group,
    group_vis,
    issue,
    level,
    lookup,
    mapped,
    membership,
    project,
    ref,
    request,
    role,
    role_vis,
    state,
    user,
)

from brain.connectors.jira import NO_SECURITY, AccessRequest, Holder, with_users
from brain.core.connector_api import PermissionUnknown

K1, K2 = "JIRAUSER10001", "JIRAUSER10002"


def _comment_of(value: AccessRequest) -> AccessRequest:
    """The same input for a comment without a restriction of its own on that issue."""
    return replace(value, kind="comment", comment=comment())


def both(value: AccessRequest) -> tuple[set[str], set[str]]:
    """The issue's principals and its unrestricted comment's: always equal (rule: it follows)."""
    issue_value = replace(value, kind="issue", comment=None)
    found = mapped(issue_value), mapped(_comment_of(issue_value))
    assert found[0] == found[1]
    return found


def test_user_deactivated_drops() -> None:
    first = request(project(user(K1, None), group("dev")), kind="issue", user_states=[state(K1)])
    assert both(first)[0] == {U(K1), G("dev")}
    second = replace(first, user_states=(state(K1, False),))
    assert both(second)[0] == {G("dev")}


def test_username_renamed_keeps_the_principal() -> None:
    holders = (Holder("user", None, by_name("old-name")),)
    before = with_users(holders, [lookup("old-name", K1)])
    renamed = (Holder("user", None, by_name("new-name")),)
    after = with_users(renamed, [lookup("new-name", K1)])
    one = both(request(project(*before), kind="issue"))[0]
    two = both(request(project(*after), kind="issue"))[0]
    assert one == two == {U(K1)}


def test_reused_username_never_inherits_a_key_grant() -> None:
    # K1 was "old-name" and was renamed; K2 now has the username "old-name".
    grant = (user(K1),)
    found = both(request(project(*grant), kind="issue"))[0]
    assert found == {U(K1)}
    by_old_name = with_users((Holder("user", None, by_name("old-name")),), [lookup("old-name", K2)])
    assert both(request(project(*by_old_name), kind="issue"))[0] == {U(K2)}
    assert U(K2) not in found


def test_group_renamed_gives_the_new_principal() -> None:
    before = both(request(project(group("dev-team")), kind="issue"))[0]
    after = both(request(project(group("developers")), kind="issue"))[0]
    assert before == {G("dev-team")}
    assert after == {G("developers")}


def test_removed_from_browse_role_level_or_visibility_drops() -> None:
    roles = [actors("R1", [ref(K1)], ["dev"])]
    browse = project(group("ops"), role("R1"), levels=["L1"])
    value = request(browse, kind="issue", roles=roles)
    assert both(value)[0] == {G("ops"), G("dev"), U(K1)}
    assert both(replace(value, project=project(role("R1"), levels=["L1"])))[0] == {G("dev"), U(K1)}
    assert both(replace(value, roles=(actors("R1", [], ["dev"]),)))[0] == {G("ops"), G("dev")}
    secured = replace(
        value,
        issue=issue("L1"),
        security_level=level("L1", group("dev"), user(K1)),
        memberships=(membership("ops", []),),
    )
    assert both(secured)[0] == {G("dev"), U(K1)}
    assert both(replace(secured, security_level=level("L1", group("dev"))))[0] == {G("dev")}
    restricted = replace(value, kind="comment", comment=comment(group_vis("dev")))
    assert mapped(restricted) == {G("dev")}
    by_role = replace(value, kind="comment", comment=comment(role_vis("R1")))
    assert mapped(by_role) == {G("dev"), U(K1)}
    assert mapped(replace(by_role, roles=(actors("R1", [], ["dev"]),))) == {G("dev")}


def test_security_level_set_and_cleared() -> None:
    open_issue = request(project(group("a"), group("b"), levels=["L1"]), kind="issue")
    assert both(open_issue)[0] == {G("a"), G("b")}
    listings = (membership("a", []),)
    secured = replace(
        open_issue, issue=issue("L1"), security_level=level("L1", group("b")), memberships=listings
    )
    assert both(secured)[0] == {G("b")}
    cleared = replace(secured, issue=issue(NO_SECURITY))
    assert both(cleared)[0] == {G("a"), G("b")}  # widens to the browse level only


def test_issue_moved_to_another_project() -> None:
    first = project(group("a"), levels=["L1"], ident="10000")
    value = request(first, issue_value=issue("L1"), security_level=level("L1", group("a")))
    assert both(value)[0] == {G("a")}
    second = project(group("b"), levels=["L2"], ident="10001")
    moved = replace(value, project=second, issue=issue("L2", project_id="10001"))
    moved = replace(moved, security_level=level("L2", group("b")))
    assert both(moved)[0] == {G("b")}
    stale = replace(
        moved, issue=issue("L1", project_id="10001"), security_level=level("L1", group("a"))
    )
    for kind in ("issue", "comment"):
        with pytest.raises(PermissionUnknown):
            mapped(replace(stale, kind=kind, comment=comment() if kind == "comment" else None))
    old_roles = replace(moved, roles=(actors("R1", [ref(K1)], project_id="10000"),))
    with pytest.raises(PermissionUnknown):
        mapped(old_roles)
