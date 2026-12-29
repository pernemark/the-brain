"""Jira Cloud permission reads as M06-11 values (M06-12 decision 8). Pure: no I/O.

Shapes, as the public "Jira Cloud platform REST API" (version 2) documents them:

- **Project** (``GET project/{id}``): ``id``, ``key``, ``projectTypeKey``, ``style``, ``lead`` (a
  user with ``accountId``) and, where given, ``archived`` and ``deleted``. It must be a configured
  project. The documented example of a live project has neither flag, so an absent one is false;
  any value but a boolean is unknown.
- **Issue** (``GET issue/{id}?fields=...``): ``archived`` where given, a boolean, absent is false
  (public reports say Cloud does not give it); ``security`` present and null is ``NO_SECURITY``,
  absent is unknown, an object gives its ``id``. ``reporter`` and ``assignee`` null are nobody,
  absent unknown, a user gives its ``accountId``. A custom field that a grant names is read by the
  kind of that grant: a user picker's entries give account ids, a group picker's ``groupId``;
  an entry without the id of its kind gives nobody. A field the response does not hold is left
  out (``issue_context_unknown``); null is empty.
- **Security scheme** (``GET project/{id}/issuesecuritylevelscheme``): ``id`` and ``levels``.
- **Roles** (``GET project/{id}/roledetails``): ``id`` and ``name`` of every role.
- **User** (``GET user?accountId=``): a state only when ``accountId`` equals the id asked exactly.

Anything outside these shapes raises :class:`PermissionUnknown` with fixed text.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from brain.connectors.jiracloud.access_model import (
    NO_SECURITY,
    NOBODY,
    FieldValue,
    Holder,
    Issue,
    Nobody,
    NoSecurity,
    RoleRef,
    UserRef,
    UserState,
)
from brain.connectors.jiracloud.items_policy import numeric_id
from brain.connectors.jiracloud.payload_policy import parse_user
from brain.connectors.jiracloud.value_check import MAX_LISTING, unknown

USER_FIELD = "userCustomField"
GROUP_FIELD = "groupCustomField"
BASE_FIELDS = ("project", "reporter", "assignee", "security", "archived")


@dataclass(frozen=True, repr=False)
class ProjectRead:
    id: str
    key: str
    type: str
    style: str
    archived: bool
    lead: UserRef
    read_at: datetime

    def __repr__(self) -> str:
        return "<ProjectRead>"


def _dict(value: object) -> dict[str, object]:
    if type(value) is not dict:
        raise unknown("a Jira response is not in the documented shape")
    return value


def _list(value: object) -> list[object]:
    if type(value) is not list or len(value) > MAX_LISTING:
        raise unknown("a Jira response listing is not in the documented shape")
    return value


def any_id(value: object) -> str | None:
    """A numeric id given as a JSON number or a string of ASCII digits, as text."""
    if type(value) is int and value >= 0:
        return numeric_id(str(value))
    return numeric_id(value)


def _text(value: object) -> str | None:
    return value if type(value) is str and value else None


def _user(value: object) -> UserRef:
    return UserRef(_text(_dict(value).get("accountId")))


def project_read(body: object, project_id: str, keys: Sequence[str], at: datetime) -> ProjectRead:
    project = _dict(body)
    key = project.get("key")
    if any_id(project.get("id")) != project_id or type(key) is not str or key not in keys:
        raise unknown("the Jira project is not a configured project")
    archived, deleted = project.get("archived", False), project.get("deleted", False)
    if type(archived) is not bool or type(deleted) is not bool:
        raise unknown("the Jira project archived state is unknown")
    lead = project.get("lead")
    return ProjectRead(
        project_id,
        key,
        _text(project.get("projectTypeKey")) or "",
        _text(project.get("style")) or "",
        archived or deleted,
        UserRef(None) if lead is None else _user(lead),
        at,
    )


def field_kinds(holders: Iterable[Holder]) -> dict[str, frozenset[str]]:
    """Custom field id to the kinds of grant naming it."""
    kinds: dict[str, set[str]] = {}
    for holder in holders:
        if holder.type in (USER_FIELD, GROUP_FIELD) and holder.value and not holder.unusable:
            kinds.setdefault(holder.value, set()).add(holder.type)
    return {field: frozenset(found) for field, found in kinds.items()}


def _field(field_id: str, value: object, kinds: frozenset[str]) -> FieldValue:
    if value is None:
        return FieldValue(field_id)
    users: list[UserRef] = []
    groups: list[str] = []
    for raw in _list(value) if type(value) is list else [value]:
        entry = _dict(raw)
        if USER_FIELD in kinds and "accountId" in entry:
            users.append(_user(entry))
        group = _text(entry.get("groupId"))
        if GROUP_FIELD in kinds and "accountId" not in entry and group is not None:
            groups.append(group)
    return FieldValue(field_id, tuple(users), tuple(groups))


def _slot(fields: dict[str, object], name: str) -> UserRef | Nobody | None:
    if name not in fields:
        return None
    value = fields[name]
    return NOBODY if value is None else _user(value)


def _security(fields: dict[str, object]) -> str | NoSecurity | None:
    if "security" not in fields:
        return None
    value = fields["security"]
    if value is None:
        return NO_SECURITY
    ident = any_id(_dict(value).get("id"))
    if ident is None:
        raise unknown("the Jira issue security level has no id")
    return ident


def issue_ids(body: object) -> tuple[str, str]:
    """The issue's id and its project's id."""
    issue = _dict(body)
    fields = _dict(issue.get("fields"))
    ident = numeric_id(issue.get("id"))
    project = any_id(_dict(fields.get("project")).get("id"))
    if ident is None or project is None:
        raise unknown("the Jira issue has no id or project")
    return ident, project


def issue_read(
    body: object, extra: object | None, kinds: dict[str, frozenset[str]], at: datetime
) -> Issue:
    """The issue of ``body``; ``extra`` is the read of the custom fields ``kinds`` names."""
    ident, project = issue_ids(body)
    fields = _dict(_dict(body).get("fields"))
    archived = fields.get("archived", False)
    if type(archived) is not bool:
        raise unknown("the Jira issue archived state is unknown")
    values: list[FieldValue] = []
    if kinds:
        given = _dict(_dict(extra).get("fields"))
        values = [_field(f, given[f], kinds[f]) for f in sorted(kinds) if f in given]
    reporter, assignee = _slot(fields, "reporter"), _slot(fields, "assignee")
    return Issue(ident, project, archived, reporter, assignee, _security(fields), values, at)


def level_scheme(body: object) -> tuple[str, tuple[str, ...]]:
    """The id of the project's issue security scheme and the ids of its levels."""
    scheme = _dict(body)
    ident = any_id(scheme.get("id"))
    if ident is None:
        raise unknown("a Jira issue security scheme has no id")
    levels = []
    for raw in _list(scheme.get("levels")):
        level = any_id(_dict(raw).get("id"))
        if level is None:
            raise unknown("a Jira security level has no id")
        levels.append(level)
    return ident, tuple(levels)


def role_refs(body: object) -> tuple[RoleRef, ...]:
    refs = []
    for raw in _list(body):
        role = _dict(raw)
        ident, name = any_id(role.get("id")), role.get("name")
        if ident is None or type(name) is not str or not name:
            raise unknown("a Jira project role has no id or name")
        refs.append(RoleRef(ident, name))
    return tuple(refs)


def user_state(body: object, account: str, at: datetime) -> UserState | None:
    """The state ``body`` gives of ``account``; None when it is another account's."""
    user = parse_user(body)
    if user.value != account:
        return None
    return UserState(account, user.active, user.account_type, at)


def role_ids(holders: Iterable[Holder]) -> set[str]:
    return {h.value for h in holders if h.type == "projectRole" and h.value and not h.unusable}
