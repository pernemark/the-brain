"""Jira permission reads as M06-5 values (M06-6 decisions 3 and 11). Pure: no I/O.

Shapes, as the public "Jira Server platform REST API reference" (9.12) and "Jira Software Data
Center REST API Reference" (10.0) document them:

- **Project** (``GET project/{id}``): ``id``, ``key``, ``projectTypeKey``, ``archived`` and
  ``lead`` (a user with ``key``). The project must be a configured one. A missing or non-boolean
  ``archived`` is unknown; a missing ``projectTypeKey`` is an unmapped type (both raise in the
  mapping or here); a lead without a ``key`` is unresolved (never read by name).
- **Issue** (``GET issue/{id}?fields=...``): ``security`` present and null is ``NO_SECURITY``,
  absent is unknown, an object gives its ``id``. ``reporter`` and ``assignee`` null are nobody,
  absent unknown, a user object gives its ``key`` only. A custom field that a grant names is read
  by the kind of that grant: a user picker's entries give user keys, a group picker's entries
  give group names; an entry of the other kind (a group in a user field, a user, which has a
  ``key``, in a group field) gives nobody. A field the response does not hold is left out
  (``issue_context_unknown``); null is empty.
- **Security scheme** (``GET project/{id}/issuesecuritylevelscheme``): ``levels`` with ``id``.
- **Roles** (``GET role``): ``id`` and ``name`` of every project role.
- **User** (``GET user?key=`` and ``GET user?username=``): a state only when ``key`` equals the key
  asked exactly and ``active`` is a bool; a lookup gives a key only when ``name`` equals the name
  asked exactly, and the key only from ``key``.

Anything outside these shapes raises :class:`PermissionUnknown` with fixed text.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from brain.connectors.jira.access_model import (
    NO_SECURITY,
    NOBODY,
    FieldValue,
    Holder,
    Issue,
    Nobody,
    NoSecurity,
    RoleRef,
    UserLookup,
    UserRef,
    UserState,
)
from brain.connectors.jira.items_policy import numeric_id
from brain.connectors.jira.principal_policy import fold_group_name
from brain.connectors.jira.value_check import MAX_LISTING, unknown

USER_FIELD = "userCustomField"
GROUP_FIELD = "groupCustomField"
BASE_FIELDS = ("project", "archived", "reporter", "assignee", "security")


@dataclass(frozen=True, repr=False)
class ProjectRead:
    id: str
    key: str
    type: str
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


def _user(value: object) -> UserRef:
    user = _dict(value)
    key = user.get("key")
    return UserRef("key", key if type(key) is str and key else None)


def project_read(body: object, project_id: str, keys: Sequence[str], at: datetime) -> ProjectRead:
    project = _dict(body)
    key = project.get("key")
    if any_id(project.get("id")) != project_id or type(key) is not str or key not in keys:
        raise unknown("the Jira project is not a configured project")
    archived = project.get("archived")
    if type(archived) is not bool:
        raise unknown("the Jira project archived state is unknown")
    kind = project.get("projectTypeKey")
    lead = project.get("lead")
    lead_ref = _user(lead) if lead is not None else UserRef("key", None)
    return ProjectRead(project_id, key, kind if type(kind) is str else "", archived, lead_ref, at)


def field_kinds(holders: Iterable[Holder]) -> dict[str, frozenset[str]]:
    """Custom field id to the kinds of grant naming it."""
    kinds: dict[str, set[str]] = {}
    for holder in holders:
        if holder.type in (USER_FIELD, GROUP_FIELD) and holder.parameter:
            kinds.setdefault(holder.parameter, set()).add(holder.type)
    return {field: frozenset(found) for field, found in kinds.items()}


def _entries(value: object) -> list[object]:
    return _list(value) if type(value) is list else [value]


def _field(field_id: str, value: object, kinds: frozenset[str]) -> FieldValue:
    if value is None:
        return FieldValue(field_id)
    users: list[UserRef] = []
    groups: list[str] = []
    for raw in _entries(value):
        entry = _dict(raw)
        if USER_FIELD in kinds and "key" in entry:
            users.append(_user(entry))
        name = entry.get("name")
        if GROUP_FIELD in kinds and "key" not in entry and type(name) is str and name:
            groups.append(fold_group_name(name))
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


def level_ids(body: object) -> tuple[str, ...]:
    ids = []
    for raw in _list(_dict(body).get("levels")):
        ident = any_id(_dict(raw).get("id"))
        if ident is None:
            raise unknown("a Jira security level has no id")
        ids.append(ident)
    return tuple(ids)


def role_refs(body: object) -> tuple[RoleRef, ...]:
    refs = []
    for raw in _list(body):
        role = _dict(raw)
        ident, name = any_id(role.get("id")), role.get("name")
        if ident is None or type(name) is not str or not name:
            raise unknown("a Jira project role has no id or name")
        refs.append(RoleRef(ident, name))
    return tuple(refs)


def user_state(body: object | None, key: str, at: datetime) -> UserState | None:
    if type(body) is not dict:
        return None
    active = body.get("active")
    if body.get("key") != key or type(body.get("key")) is not str or type(active) is not bool:
        return None
    return UserState(key, active, at)


def user_lookup(body: object | None, name: str, at: datetime) -> UserLookup:
    if type(body) is not dict or body.get("name") != name or type(body.get("name")) is not str:
        return UserLookup(name, None, None, at)
    key, active = body.get("key"), body.get("active")
    return UserLookup(
        name,
        key if type(key) is str and key else None,
        active if type(active) is bool else None,
        at,
    )


def member_keys(values: Sequence[object]) -> tuple[tuple[str, ...], bool]:
    """The keys of one page of group members, and whether every entry had one."""
    keys = []
    whole = True
    for raw in values:
        key = raw.get("key") if type(raw) is dict else None
        if type(key) is str and key:
            keys.append(key)
        else:
            whole = False
    return tuple(keys), whole


def role_ids(holders: Iterable[Holder]) -> set[str]:
    return {h.parameter for h in holders if h.type == "projectRole" and h.parameter}


def user_names(holders: Iterable[Holder]) -> set[str]:
    return {
        h.user.value
        for h in holders
        if h.user is not None and h.user.by == "name" and h.user.value is not None
    }
