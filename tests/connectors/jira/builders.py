"""Builders of synthetic Jira permission inputs for the M06-5 tests.

Synthetic: every name, key and id is invented (hosts under ``example.test``, RFC 2606; users such
as ``synthetic-user-1``); shapes follow the public Jira Data Center REST documentation. No real
installation, company, person or Atlassian host appears.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote_to_bytes

from brain.connectors.jira import (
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
    Site,
    UserLookup,
    UserRef,
    UserState,
    map_access,
)
from brain.connectors.jira.access_model import Visibility

INSTANCE = "jira.example.test"
PROJECT_ID = "10000"
ISSUE_ID = "20000"
COMMENT_ID = "30000"
T0 = datetime(2026, 1, 1, tzinfo=UTC)
AUTH = f"jira:authenticated/{INSTANCE}"


def at(minutes: int) -> datetime:
    """A synthetic read time ``minutes`` after T0 (always in the past)."""
    return T0 + timedelta(minutes=minutes)


def ref(key: str | None, active: bool | None = True) -> UserRef:
    return UserRef("key", key, active)


def by_name(name: str) -> UserRef:
    return UserRef("name", name)


def anyone() -> Holder:
    return Holder("anyone")


def authenticated() -> Holder:
    return Holder("applicationRole")


def app(key: str) -> Holder:
    return Holder("applicationRole", key)


def group(name: str) -> Holder:
    return Holder("group", name)


def user(key: str | None, active: bool | None = True) -> Holder:
    return Holder("user", None, ref(key, active))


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
    archived: bool = False,
    lead_ref: UserRef | None = None,
    levels: Iterable[str] | None = (),
    roles: Iterable[RoleRef] | None = None,
    ident: str = PROJECT_ID,
    read_at: datetime | None = None,
) -> Project:
    given = grants(*browse) if grants_value == "default" else grants_value
    return Project(
        ident,
        kind,
        archived,
        lead_ref,
        given,  # type: ignore[arg-type]
        None if levels is None else tuple(levels),
        None if roles is None else tuple(roles),
        read_at or at(10),
    )


def actors(
    role_id: str,
    users: Iterable[UserRef] = (),
    groups: Iterable[str] = (),
    *,
    project_id: str = PROJECT_ID,
    unrecognised: int = 0,
    read_at: datetime | None = None,
) -> RoleActors:
    parsed = Actors(role_id, tuple(users), tuple(groups), unrecognised)
    return RoleActors(project_id, parsed, read_at or at(10))


def issue(
    security: str | NoSecurity | None = NO_SECURITY,
    *,
    reporter_ref: UserRef | Nobody | None = NOBODY,
    assignee_ref: UserRef | Nobody | None = NOBODY,
    fields: Iterable[FieldValue] = (),
    project_id: str = PROJECT_ID,
    archived: bool = False,
    ident: str = ISSUE_ID,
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


def comment(
    visibility: Visibility | None = NO_VISIBILITY,
    *,
    issue_id: str = ISSUE_ID,
    ident: str = COMMENT_ID,
    read_at: datetime | None = None,
) -> Comment:
    return Comment(ident, issue_id, visibility, read_at or at(10))


def level(
    ident: str, *holders: Holder, complete: bool = True, read_at: datetime | None = None
) -> SecurityLevel:
    return SecurityLevel(ident, grants(*holders, complete=complete, read_at=read_at))


def membership(
    name: str, members: Iterable[str], *, complete: bool = True, read_at: datetime | None = None
) -> Membership:
    return Membership(name, tuple(members), complete, read_at or at(10))


def state(key: str, active: bool = True, read_at: datetime | None = None) -> UserState:
    return UserState(key, active, read_at or at(10))


def lookup(
    name: str, key: str | None, active: bool | None = True, read_at: datetime | None = None
) -> UserLookup:
    return UserLookup(name, key, active, read_at or at(10))


def site(anonymous: bool | None = False, read_at: datetime | None = None) -> Site:
    return Site(anonymous, read_at or at(10))


def group_vis(name: str) -> GroupVisibility:
    return GroupVisibility(name)


def role_vis(role_id: str | None = None, name: str | None = None) -> RoleVisibility:
    return RoleVisibility(role_id, name)


def request(
    project_value: Project | None = None,
    *,
    kind: str | None = None,
    site_value: Site | None = None,
    issue_value: Issue | None = None,
    comment_value: Comment | None = None,
    security_level: SecurityLevel | None = None,
    roles: Iterable[RoleActors] = (),
    memberships: Iterable[Membership] = (),
    user_states: Iterable[UserState] = (),
    instance: str = INSTANCE,
) -> AccessRequest:
    if kind is None:
        kind = "comment" if comment_value else "issue" if issue_value else "project"
    if kind != "project" and issue_value is None:
        issue_value = issue()
    if kind == "comment" and comment_value is None:
        comment_value = comment()
    return AccessRequest(
        instance=instance,
        kind=kind,
        project=project_value or project(group("staff")),
        site=site_value or site(),
        issue=issue_value,
        comment=comment_value,
        security_level=security_level,
        roles=tuple(roles),
        memberships=tuple(memberships),
        user_states=tuple(user_states),
    )


def principals(result: AccessResult) -> set[str]:
    return {principal.value for principal in result.evidence.principals}


def mapped(value: AccessRequest) -> set[str]:
    return principals(map_access(value))


def reasons(result: AccessResult) -> dict[str, int]:
    return dict(result.reasons)


def G(name: str, instance: str = INSTANCE) -> str:
    return f"jira:group/{instance}/{name}"


def U(key: str, instance: str = INSTANCE) -> str:
    return f"jira:user/{instance}/{key}"


def A(key: str, instance: str = INSTANCE) -> str:
    return f"jira:app/{instance}/{key}"


def decode(escaped: str) -> str:
    """Percent-decoding of an escaped id part (UTF-8 with ``surrogatepass``)."""
    raw = unquote_to_bytes(escaped.encode("utf-8", "surrogatepass"))
    return raw.decode("utf-8", "surrogatepass")
