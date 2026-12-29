"""Checks an :class:`AccessRequest` and turns it into plain checked values (M06-11 criterion 2).

Every field is read and checked here, once, before the mapping uses it: exact types and times
(:mod:`brain.connectors.jiracloud.value_check`), the item kind and its parts (an issue or comment
item has its issue, a comment item its comment, a project item neither), one actor listing per
role, all for this project, one membership listing per group, one state per account, at most
100,000 entries in any listing. Group and account ids are taken as written: nothing is folded. Any
failure, an attribute that cannot be read included, raises :class:`PermissionUnknown` with fixed
text and no chained exception.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from brain.connectors.jiracloud.access_model import (
    AccessRequest,
    Actors,
    Comment,
    FieldValue,
    GroupVisibility,
    Issue,
    Membership,
    NoSecurity,
    NoVisibility,
    Project,
    RoleActors,
    RoleRef,
    RoleVisibility,
    SecurityLevel,
    UserState,
)
from brain.connectors.jiracloud.access_walk import Listing, People, Slot, State, Walk
from brain.connectors.jiracloud.value_check import (
    flag,
    items,
    of_type,
    optional_text,
    text,
    unknown,
    usable,
)
from brain.core.connector_api import PermissionUnknown

KINDS = ("project", "issue", "comment")
# The instance key's alphabet: printable ASCII without `/` (it ends the key in an id) or `,`.
_INSTANCE = re.compile(r"[!-+\--.0-~]{1,128}")


@dataclass(frozen=True, repr=False)
class Checked:
    instance: str
    kind: str
    project_id: str
    project_type: str
    project_style: str
    project_archived: bool
    browse: Listing | None
    security_levels: frozenset[str] | None
    role_names: tuple[tuple[str, str], ...] | None
    roles: dict[str, People]
    lead: Slot
    issue_project_id: str | None
    issue_archived: bool
    reporter: Slot
    assignee: Slot
    security: str | NoSecurity | None
    fields: dict[str, People]
    level: tuple[str, Listing] | None
    comment_issue_id: str | None
    visibility: NoVisibility | GroupVisibility | RoleVisibility | None
    issue_id: str | None
    memberships: dict[str, tuple[frozenset[str], bool]]
    states: dict[str, list[State]]
    read_at: datetime

    def __repr__(self) -> str:
        return f"<Checked {len(self.roles)} roles>"


def _project(walk: Walk, value: object) -> tuple[Project, Listing | None]:
    project = of_type(value, Project)
    walk.moment(project.read_at)
    browse = None if project.browse is None else walk.listing(project.browse)
    return project, browse


def _role_names(value: object) -> tuple[tuple[str, str], ...] | None:
    if value is None:
        return None
    return tuple(
        (text(role.id), text(role.name)) for role in (of_type(r, RoleRef) for r in items(value))
    )


def _roles(walk: Walk, value: object, project_id: str) -> dict[str, People]:
    found: dict[str, People] = {}
    for raw in items(value):
        listing = of_type(raw, RoleActors)
        if text(listing.project_id) != project_id:
            raise unknown("a role actor listing belongs to another project")
        actors = of_type(listing.actors, Actors)
        role_id = text(actors.role_id)
        if role_id in found:
            raise unknown("a role has two actor listings")
        found[role_id] = walk.people(actors.users, actors.groups, actors.unrecognised)
        walk.moment(listing.read_at)
    return found


def _fields(walk: Walk, value: object) -> dict[str, People]:
    found: dict[str, People] = {}
    for raw in items(value):
        field = of_type(raw, FieldValue)
        ident = text(field.field_id)
        if ident in found:
            raise unknown("a custom field is given twice")
        found[ident] = walk.people(field.users, field.groups)
    return found


def _visibility(value: object) -> NoVisibility | GroupVisibility | RoleVisibility | None:
    if value is None or type(value) is NoVisibility:
        return value
    if type(value) is GroupVisibility:
        return GroupVisibility(optional_text(value.group_id))
    if type(value) is RoleVisibility:
        role_id, role_name = optional_text(value.role_id), optional_text(value.role_name)
        if (role_id is None) == (role_name is None):
            raise unknown("a role visibility names neither or both of a role id and a name")
        return RoleVisibility(role_id, role_name)
    raise unknown("a comment visibility has an unknown type")


def _security(value: object) -> str | NoSecurity | None:
    if value is None or type(value) is NoSecurity:
        return value
    return text(value)


def _memberships(walk: Walk, value: object) -> dict[str, tuple[frozenset[str], bool]]:
    found: dict[str, tuple[frozenset[str], bool]] = {}
    for raw in items(value):
        listing = of_type(raw, Membership)
        group = text(listing.group_id)
        if group in found:
            raise unknown("a group has two membership listings")
        members = [text(member) for member in items(listing.members)]
        complete = flag(listing.complete)
        walk.moment(listing.read_at)
        if usable(group):
            found[group] = (frozenset(m for m in members if usable(m)), complete)
    return found


def _user_states(walk: Walk, value: object) -> None:
    seen: set[str] = set()
    for raw in items(value):
        state = of_type(raw, UserState)
        ident = text(state.account_id)
        if ident in seen:
            raise unknown("a user has two states")
        seen.add(ident)
        walk.state(ident, state.active, state.account_type)
        walk.moment(state.read_at)


def _oldest(walk: Walk) -> datetime:
    # Called last among the arguments above: every part has added its read time by then.
    return min(walk.times)


def _checked(value: object) -> Checked:
    request = of_type(value, AccessRequest)
    walk = Walk()
    instance = text(request.instance)
    if _INSTANCE.fullmatch(instance) is None:
        raise unknown("the instance key is not a valid instance key")
    kind = text(request.kind)
    if kind not in KINDS:
        raise unknown("the item kind is not project, issue or comment")
    project, browse = _project(walk, request.project)
    project_id = text(project.id)
    issue = None if request.issue is None else of_type(request.issue, Issue)
    comment = None if request.comment is None else of_type(request.comment, Comment)
    if (issue is None) != (kind == "project") or (comment is None) != (kind != "comment"):
        raise unknown("the item kind does not match the parts given")
    levels = project.security_levels
    level = None
    if request.security_level is not None:
        given = of_type(request.security_level, SecurityLevel)
        level = (text(given.id), walk.listing(given.grants))
    if issue is not None:
        walk.moment(issue.read_at)
    if comment is not None:
        walk.moment(comment.read_at)
        text(comment.id)
    _user_states(walk, request.user_states)
    return Checked(
        instance=instance,
        kind=kind,
        project_id=project_id,
        project_type=text(project.type),
        project_style=text(project.style),
        project_archived=flag(project.archived),
        browse=browse,
        security_levels=None if levels is None else frozenset(text(i) for i in items(levels)),
        role_names=_role_names(project.roles),
        roles=_roles(walk, request.roles, project_id),
        lead=walk.slot(project.lead, nobody=False),
        issue_project_id=None if issue is None else text(issue.project_id),
        issue_archived=False if issue is None else flag(issue.archived),
        reporter=("unknown", None) if issue is None else walk.slot(issue.reporter, nobody=True),
        assignee=("unknown", None) if issue is None else walk.slot(issue.assignee, nobody=True),
        security=None if issue is None else _security(issue.security),
        fields={} if issue is None else _fields(walk, issue.fields),
        level=level,
        comment_issue_id=None if comment is None else text(comment.issue_id),
        visibility=None if comment is None else _visibility(comment.visibility),
        issue_id=None if issue is None else text(issue.id),
        memberships=_memberships(walk, request.memberships),
        states=walk.states,
        read_at=_oldest(walk),
    )


def checked(value: object) -> Checked:
    """The checked form of ``value``; raise :class:`PermissionUnknown` (fixed text) otherwise.

    An unexpected error (an attribute deleted from a frozen value, a hash that raises) is replaced
    outside the ``except`` block, so no exception carrying input text is chained to it.
    """
    try:
        return _checked(value)
    except PermissionUnknown as error:
        failure: PermissionUnknown = PermissionUnknown(*error.args)
    except Exception:
        failure = unknown("the permission input cannot be read")
    raise failure
