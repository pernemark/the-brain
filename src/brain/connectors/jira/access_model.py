"""The input of the Jira permission mapping: what M06-6 reads for one item, as plain values (M06-5).

Construction checks nothing; :mod:`brain.connectors.jira.access_check` checks every field when the
mapping runs, with exact types ("Connector items" rule 13: ``type(x) is str``, ``is bool``,
``tuple`` or ``list`` containers, never an ABC or a subclass) and exact times (rule 14: exactly
``datetime`` whose ``tzinfo`` is exactly ``timezone`` or ``ZoneInfo``, aware, not in the future).

States that decide whether a level exists are three-valued: a value, an explicit "none" marker
(:data:`NO_SECURITY`, :data:`NO_VISIBILITY`, :data:`NOBODY`) or None for unknown. Group names in
the model are already folded (``principal_policy.fold_group_name``); a name that is not raises.
``repr`` and ``str`` of every value show counts only, never connector text.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from brain.connectors.jira.value_check import Quiet


def _count(value: object) -> str:
    """The length of a tuple or list for a ``repr``, ``?`` for anything else (never raises)."""
    return str(len(value)) if type(value) is tuple or type(value) is list else "?"


@dataclass(frozen=True, repr=False)
class UserRef(Quiet):
    """A reference to one user: ``by`` is ``"key"`` or ``"name"`` (username) as the field the
    documentation names; ``value`` None when the source gave no usable field (unresolved).
    ``active`` and ``read_at`` are set when the reference carries a user state (a username lookup
    of :func:`with_users`, or the ``active`` flag of an expanded user object)."""

    by: str
    value: str | None
    active: bool | None = None
    read_at: datetime | None = None


@dataclass(frozen=True, repr=False)
class Nobody(Quiet):
    """The source states that a reporter or assignee is empty (for example "unassigned")."""


NOBODY = Nobody()


@dataclass(frozen=True, repr=False)
class Holder(Quiet):
    """One permission holder: Jira's ``holder.type``, its ``parameter`` (a folded group name, a
    role id, an application key or a custom field id) and, for a ``user`` holder, the user."""

    type: str
    parameter: str | None = None
    user: UserRef | None = None


@dataclass(frozen=True, repr=False)
class Grants:
    """One holder listing (browse grants or a security level's holders) and whether it is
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
    """The actors of one project role as parsed: users, folded groups, and how many actors of
    another type were listed (they grant nothing here)."""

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
    """A project: its type, archived flag, lead (None when not given), ``BROWSE_PROJECTS`` grants
    (None when unknown), issue security level ids (empty without a scheme, None when unknown) and
    roles listing (None when not read)."""

    id: str
    type: str
    archived: bool
    lead: UserRef | None
    browse: Grants | None
    security_levels: Sequence[str] | None
    roles: Sequence[RoleRef] | None
    read_at: datetime


@dataclass(frozen=True, repr=False)
class FieldValue:
    """The users and folded groups an issue's custom field holds (empty when explicitly empty)."""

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
    """An issue: ``security`` is :data:`NO_SECURITY`, a level id, or None when unknown;
    ``reporter`` and ``assignee`` are a user, :data:`NOBODY`, or None when not given; ``fields``
    holds the custom fields that grants name (a field not listed is not given)."""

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
    """The holders of the issue security level ``id``."""

    id: str
    grants: Grants


@dataclass(frozen=True, repr=False)
class NoVisibility(Quiet):
    """The source states that a comment has no visibility restriction."""


NO_VISIBILITY = NoVisibility()


@dataclass(frozen=True, repr=False)
class GroupVisibility(Quiet):
    """A comment visible to one group (folded name)."""

    group: str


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
    """The members (user keys) of one folded group as the source reports them."""

    group: str
    members: Sequence[str]
    complete: bool
    read_at: datetime

    def __repr__(self) -> str:
        return f"<Membership {_count(self.members)} members>"


@dataclass(frozen=True, repr=False)
class UserState(Quiet):
    """Whether the user with this key is active, as read at ``read_at``."""

    key: str
    active: bool
    read_at: datetime


@dataclass(frozen=True, repr=False)
class UserLookup(Quiet):
    """M06-6's lookup of one username: the user's key (None when there is none) and state."""

    name: str
    key: str | None
    active: bool | None
    read_at: datetime


@dataclass(frozen=True, repr=False)
class Site(Quiet):
    """The site anonymous access setting: True, False, or None when unknown."""

    anonymous: bool | None
    read_at: datetime


@dataclass(frozen=True, repr=False)
class AccessRequest:
    """Everything the mapping needs for one item of kind ``project``, ``issue`` or ``comment``.
    ``roles`` are the actor listings of this project's roles; ``security_level`` the holders of
    the issue's level when it has one."""

    instance: str
    kind: str
    project: Project
    site: Site
    issue: Issue | None = None
    comment: Comment | None = None
    security_level: SecurityLevel | None = None
    roles: Sequence[RoleActors] = ()
    memberships: Sequence[Membership] = ()
    user_states: Sequence[UserState] = ()

    def __repr__(self) -> str:
        return f"<AccessRequest {_count(self.roles)} roles {_count(self.memberships)} memberships>"
