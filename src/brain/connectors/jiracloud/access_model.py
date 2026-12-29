"""The input of the Jira Cloud permission mapping: one item's access as plain values (M06-11).

Construction checks nothing; :mod:`brain.connectors.jiracloud.access_check` checks every field when
the mapping runs, with exact types ("Connector items" rule 13) and exact times (rule 14).

States that decide whether a level exists are three-valued: a value, an explicit "none" marker
(:data:`NO_SECURITY`, :data:`NO_VISIBILITY`, :data:`NOBODY`) or None for unknown. Users are known
by account id and groups by group id; the model has no user name, e-mail address, user key, display
name or group name. Role names are here only because a comment names a role by name. ``repr`` and
``str`` of every value show counts only, never connector text.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from brain.connectors.jiracloud.value_check import Quiet


def _count(value: object) -> str:
    """The length of a tuple or list for a ``repr``, ``?`` for anything else (never raises)."""
    return str(len(value)) if type(value) is tuple or type(value) is list else "?"


@dataclass(frozen=True, repr=False)
class UserRef(Quiet):
    """A reference to one account: ``value`` is its ``accountId``, None when the source gave none.
    ``active``, ``account_type`` and ``read_at`` are set when the reference came with the account's
    state (an expanded user object, a member listing, a user read)."""

    value: str | None
    active: bool | None = None
    account_type: str | None = None
    read_at: datetime | None = None


@dataclass(frozen=True, repr=False)
class Nobody(Quiet):
    """The source states that a reporter or assignee is empty (for example "unassigned")."""


NOBODY = Nobody()


@dataclass(frozen=True, repr=False)
class Holder(Quiet):
    """One permission holder: ``holder.type``, its ``value`` (group id, role id, application key or
    custom field id) and, for a ``user`` holder, the account. ``unusable`` is set when the holder
    carries only a ``parameter`` or names two ids: it then grants nobody. ``parameter`` itself is
    not in the model."""

    type: str
    value: str | None = None
    user: UserRef | None = None
    unusable: bool = False


@dataclass(frozen=True, repr=False)
class Grants:
    """One holder listing (browse grants or a security level's members) and whether it is
    complete, as read at ``read_at``."""

    holders: Sequence[Holder]
    complete: bool
    read_at: datetime

    def __repr__(self) -> str:
        return f"<Grants {_count(self.holders)} holders>"


@dataclass(frozen=True, repr=False)
class RoleRef(Quiet):
    """One entry of a project's roles listing: the role id and its name."""

    id: str
    name: str


@dataclass(frozen=True, repr=False)
class Actors:
    """The actors of one project role as parsed: accounts, group ids, and how many actors of
    another type or without an id were listed (they grant nothing here)."""

    role_id: str
    users: Sequence[UserRef]
    groups: Sequence[str]
    unrecognised: int = 0

    def __repr__(self) -> str:
        return f"<Actors {_count(self.users)} users {_count(self.groups)} groups>"


@dataclass(frozen=True, repr=False)
class RoleActors(Quiet):
    """The actors of one role in the project ``project_id``, as read at ``read_at``."""

    project_id: str
    actors: Actors
    read_at: datetime


@dataclass(frozen=True, repr=False)
class Project(Quiet):
    """A project: its type and ``style``, archived flag, lead (None when not given),
    ``BROWSE_PROJECTS`` grants (None when unknown), issue security level ids (empty without a
    scheme, None when unknown) and roles listing (None when not read)."""

    id: str
    type: str
    style: str
    archived: bool
    lead: UserRef | None
    browse: Grants | None
    security_levels: Sequence[str] | None
    roles: Sequence[RoleRef] | None
    read_at: datetime


@dataclass(frozen=True, repr=False)
class FieldValue:
    """The accounts and group ids an issue's custom field holds (empty when explicitly empty)."""

    field_id: str
    users: Sequence[UserRef] = ()
    groups: Sequence[str] = ()

    def __repr__(self) -> str:
        return f"<FieldValue {_count(self.users)} users {_count(self.groups)} groups>"


@dataclass(frozen=True, repr=False)
class NoSecurity(Quiet):
    """The source states that an issue has no security level."""


NO_SECURITY = NoSecurity()


@dataclass(frozen=True, repr=False)
class Issue:
    """An issue (a sub-task too, with its own ``security``): :data:`NO_SECURITY`, a level id, or
    None when unknown; ``reporter`` and ``assignee`` are a user, :data:`NOBODY`, or None when not
    given; ``fields`` holds the custom fields that grants name."""

    id: str
    project_id: str
    archived: bool
    reporter: UserRef | Nobody | None
    assignee: UserRef | Nobody | None
    security: str | NoSecurity | None
    fields: Sequence[FieldValue]
    read_at: datetime

    def __repr__(self) -> str:
        return f"<Issue {_count(self.fields)} fields>"


@dataclass(frozen=True, repr=False)
class SecurityLevel(Quiet):
    """The members of the issue security level ``id``."""

    id: str
    grants: Grants


@dataclass(frozen=True, repr=False)
class NoVisibility(Quiet):
    """The source states that a comment has no visibility restriction."""


NO_VISIBILITY = NoVisibility()


@dataclass(frozen=True, repr=False)
class GroupVisibility(Quiet):
    """A comment visible to one group, by id; None when the source gave no id."""

    group_id: str | None


@dataclass(frozen=True, repr=False)
class RoleVisibility(Quiet):
    """A comment visible to one project role, by id or by name (exactly one of them given)."""

    role_id: str | None = None
    role_name: str | None = None


Visibility = NoVisibility | GroupVisibility | RoleVisibility


@dataclass(frozen=True, repr=False)
class Comment(Quiet):
    """A comment of the issue ``issue_id``; ``visibility`` None when unknown."""

    id: str
    issue_id: str
    visibility: Visibility | None
    read_at: datetime


@dataclass(frozen=True, repr=False)
class Membership:
    """The members (account ids) of one group, by group id, as the source reports them."""

    group_id: str
    members: Sequence[str]
    complete: bool
    read_at: datetime

    def __repr__(self) -> str:
        return f"<Membership {_count(self.members)} members>"


@dataclass(frozen=True, repr=False)
class UserState(Quiet):
    """An account's ``active`` flag and ``accountType`` (None where not given), as read."""

    account_id: str
    active: bool | None
    account_type: str | None
    read_at: datetime


@dataclass(frozen=True, repr=False)
class AccessRequest:
    """Everything the mapping needs for one item of kind ``project``, ``issue`` or ``comment``.
    ``roles`` are the actor listings of this project's roles; ``security_level`` the members of the
    issue's level when it has one."""

    instance: str
    kind: str
    project: Project
    issue: Issue | None = None
    comment: Comment | None = None
    security_level: SecurityLevel | None = None
    roles: Sequence[RoleActors] = ()
    memberships: Sequence[Membership] = ()
    user_states: Sequence[UserState] = ()

    def __repr__(self) -> str:
        return f"<AccessRequest {_count(self.roles)} roles {_count(self.memberships)} memberships>"
