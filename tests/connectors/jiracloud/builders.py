"""Builders of synthetic Jira Cloud permission inputs for the M06-11 tests.

Synthetic: hand-written; every id is made up, hosts are under the reserved ``.test`` domain. The
shapes follow the public Jira Cloud platform REST API documentation. No real site, account, company
or person appears.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote_to_bytes

from brain.connectors.jiracloud import (
    NO_SECURITY,
    NO_VISIBILITY,
    NOBODY,
    AccessRequest,
    AccessResult,
    Actors,
    Comment,
    FieldValue,
    Grants,
    GroupVisibility,
    Holder,
    Issue,
    Membership,
    Nobody,
    NoSecurity,
    Project,
    RoleActors,
    RoleRef,
    RoleVisibility,
    SecurityLevel,
    UserRef,
    UserState,
    map_access,
)
from brain.connectors.jiracloud.access_model import Visibility

INSTANCE = "synthetic.example.test"
PROJECT_ID = "10000"
ISSUE_ID = "20000"
COMMENT_ID = "30000"
T0 = datetime(2026, 1, 1, tzinfo=UTC)
AUTH = f"jiracloud:authenticated/{INSTANCE}"


def at(minutes: int) -> datetime:
    """A synthetic read time ``minutes`` after T0 (always in the past)."""
    return T0 + timedelta(minutes=minutes)


def U(ident: str) -> str:
    return f"jiracloud:user/{INSTANCE}/{ident}"


def G(ident: str) -> str:
    return f"jiracloud:group/{INSTANCE}/{ident}"


def A(key: str) -> str:
    return f"jiracloud:app/{INSTANCE}/{key}"


def decode(escaped: str) -> str:
    return unquote_to_bytes(escaped).decode("utf-8", "surrogatepass")


def ref(ident: str | None, active: bool | None = True, kind: str | None = "atlassian") -> UserRef:
    return UserRef(ident, active, kind)


def bare(ident: str | None) -> UserRef:
    """A reference that says nothing about the account's state."""
    return UserRef(ident)


def anyone() -> Holder:
    return Holder("anyone")


def authenticated() -> Holder:
    return Holder("applicationRole")


def app(key: str) -> Holder:
    return Holder("applicationRole", key)


def group(ident: str) -> Holder:
    return Holder("group", ident)


def user(ident: str | None, active: bool | None = True, kind: str | None = "atlassian") -> Holder:
    return Holder("user", None, ref(ident, active, kind))


def role(role_id: str) -> Holder:
    return Holder("projectRole", role_id)


def reporter() -> Holder:
    return Holder("reporter")


def assignee() -> Holder:
    return Holder("assignee")


def lead() -> Holder:
    return Holder("projectLead")


def user_field(field_id: str) -> Holder:
    return Holder("userCustomField", field_id)


def group_field(field_id: str) -> Holder:
    return Holder("groupCustomField", field_id)


def grants(*holders: Holder, complete: bool = True, read_at: datetime | None = None) -> Grants:
    return Grants(tuple(holders), complete, read_at or at(10))


def project(
    *browse: Holder,
    grants_value: Grants | str | None = "default",
    kind: str = "software",
    style: str = "classic",
    archived: bool = False,
    lead_ref: UserRef | None = None,
    levels: Iterable[str] | None = (),
    roles: Iterable[RoleRef] | None = None,
    ident: str = PROJECT_ID,
    read_at: datetime | None = None,
) -> Project:
    listing = grants(*browse) if grants_value == "default" else grants_value
    assert not isinstance(listing, str)
    return Project(
        ident,
        kind,
        style,
        archived,
        lead_ref,
        listing,
        None if levels is None else tuple(levels),
        None if roles is None else tuple(roles),
        read_at or at(10),
    )


def issue(
    security: str | NoSecurity | None = NO_SECURITY,
    *,
    project_id: str = PROJECT_ID,
    ident: str = ISSUE_ID,
    archived: bool = False,
    reporter_ref: UserRef | Nobody | None = NOBODY,
    assignee_ref: UserRef | Nobody | None = NOBODY,
    fields: Iterable[FieldValue] = (),
    read_at: datetime | None = None,
) -> Issue:
    return Issue(
        ident,
        project_id,
        archived,
        reporter_ref,
        assignee_ref,
        security,
        tuple(fields),
        read_at or at(10),
    )


def level(
    ident: str, *holders: Holder, complete: bool = True, read_at: datetime | None = None
) -> SecurityLevel:
    return SecurityLevel(ident, grants(*holders, complete=complete, read_at=read_at))


def comment(
    visibility: Visibility | None = NO_VISIBILITY,
    *,
    issue_id: str = ISSUE_ID,
    ident: str = COMMENT_ID,
    read_at: datetime | None = None,
) -> Comment:
    return Comment(ident, issue_id, visibility, read_at or at(10))


def group_vis(ident: str | None) -> GroupVisibility:
    return GroupVisibility(ident)


def role_vis(role_id: str | None = None, name: str | None = None) -> RoleVisibility:
    return RoleVisibility(role_id, name)


def actors(
    role_id: str,
    users: Iterable[UserRef] = (),
    groups: Iterable[str] = (),
    *,
    project_id: str = PROJECT_ID,
    unrecognised: int = 0,
    read_at: datetime | None = None,
) -> RoleActors:
    listing = Actors(role_id, tuple(users), tuple(groups), unrecognised)
    return RoleActors(project_id, listing, read_at or at(10))


def membership(
    ident: str,
    members: Iterable[str] = (),
    *,
    complete: bool = True,
    read_at: datetime | None = None,
) -> Membership:
    return Membership(ident, tuple(members), complete, read_at or at(10))


def state(
    ident: str,
    active: bool | None = True,
    kind: str | None = "atlassian",
    *,
    read_at: datetime | None = None,
) -> UserState:
    return UserState(ident, active, kind, read_at or at(10))


def request(
    project_value: Project,
    *,
    kind: str = "issue",
    issue_value: Issue | None = None,
    comment_value: Comment | None = None,
    security_level: SecurityLevel | None = None,
    roles: Iterable[RoleActors] = (),
    memberships: Iterable[Membership] = (),
    user_states: Iterable[UserState] = (),
    instance: str = INSTANCE,
) -> AccessRequest:
    if comment_value is not None:
        kind = "comment"
    if kind != "project" and issue_value is None:
        issue_value = issue()
    if kind == "comment" and comment_value is None:
        comment_value = comment()
    return AccessRequest(
        instance,
        kind,
        project_value,
        issue_value,
        comment_value,
        security_level,
        tuple(roles),
        tuple(memberships),
        tuple(user_states),
    )


def principals(result: AccessResult) -> set[str]:
    return {p.value for p in result.evidence.principals}


def got(value: AccessRequest) -> set[str]:
    result = map_access(value)
    assert result.exact == (not result.reasons)
    return principals(result)
