"""Parsers of three Jira Data Center REST shapes, and :func:`with_users` (M06-5 criterion 9). Pure.

The shapes, as the public "Jira Server platform REST API reference" (version 9.12) documents them:

- **Permission scheme** (``GET /rest/api/2/permissionscheme/{schemeId}`` with ``expand``): an
  object whose ``permissions`` is a list of grants ``{"id", "self", "holder", "permission"}``; a
  holder is ``{"type", "parameter", "expand"}`` plus, when expanded, ``user`` (a User with
  ``name``, ``key`` and ``active``), ``group``, ``field`` or ``projectRole``. Only grants whose
  ``permission`` is exactly ``BROWSE_PROJECTS`` are kept (the documentation names that key; the
  legacy ``BROWSE`` is not read). A group holder's ``parameter`` is the group name (folded here);
  a role's, a field's and an application's is their id or key. The documentation calls a user
  holder's ``parameter`` "user id" without saying key or username, so it is never read: the user
  is the expanded ``user`` object's ``key`` (by key) or, without a key, its ``name`` (by username,
  resolved only by :func:`with_users`); without either the reference is unresolved.
- **Project role** (``GET /rest/api/2/project/{projectIdOrKey}/role/{id}``): ``{"self", "name",
  "id", "description", "actors"}``; an actor is ``{"id", "displayName", "type", "name",
  "avatarUrl"}`` with ``type`` ``atlassian-group-role-actor`` (``name`` is the group name) or
  ``atlassian-user-role-actor``. The documentation does not say whether a user actor's ``name`` is
  the user key or the username (requests take usernames), so it is not read: a user actor is an
  unresolved reference, which drops (``user_unresolved``) and only narrows. Any other actor type
  is counted as unrecognised.
- **Comment** (``GET /rest/api/2/issue/{issueIdOrKey}/comment/{id}``): an optional ``visibility``
  ``{"type", "value"}`` with ``type`` ``group`` or ``role`` (the documented enumeration) and the
  group or role name in ``value``. No ``visibility`` key means no restriction; this holds only for
  the whole comment as that resource returns it. An ``identifier`` (not in the Data Center shape)
  is not read: a role is resolved by name through the project's roles listing.

Anything outside these shapes (a non-dict or non-list where the shape has one, a grant without a
``holder`` or ``permission``, a non-``str`` type or name, more than 100,000 entries) raises
:class:`PermissionUnknown` with fixed text.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import overload

from brain.connectors.jira.access_model import (
    NO_VISIBILITY,
    Actors,
    GroupVisibility,
    Holder,
    RoleVisibility,
    UserLookup,
    UserRef,
    Visibility,
)
from brain.connectors.jira.principal_policy import fold_group_name
from brain.connectors.jira.value_check import (
    MAX_LISTING,
    items,
    of_type,
    optional_flag,
    optional_text,
    text,
    unknown,
    utc_time,
)
from brain.core.connector_api import PermissionUnknown

BROWSE_PROJECTS = "BROWSE_PROJECTS"
GROUP_ACTOR = "atlassian-group-role-actor"
USER_ACTOR = "atlassian-user-role-actor"
VISIBILITY_KEYS = frozenset({"type", "value", "identifier"})


def _dict(value: object) -> dict[object, object]:
    if type(value) is not dict:
        raise unknown("a Jira payload is not in the documented shape")
    return value


def _list(value: object) -> list[object]:
    if type(value) is not list:
        raise unknown("a Jira payload is not in the documented shape")
    if len(value) > MAX_LISTING:
        raise unknown("a Jira payload listing has more than 100,000 entries")
    return value


def _str(value: object) -> str:
    if type(value) is not str:
        raise unknown("a Jira payload is not in the documented shape")
    return value


def _expanded_user(holder: dict[object, object]) -> UserRef:
    raw = holder.get("user")
    if raw is None:
        return UserRef("key", None)
    user = _dict(raw)
    active = user.get("active")
    state = active if type(active) is bool else None
    key, name = user.get("key"), user.get("name")
    if type(key) is str and key:
        return UserRef("key", key, state)
    if type(name) is str and name:
        return UserRef("name", name)
    return UserRef("key", None)


def _holder(raw: object) -> Holder:
    holder = _dict(raw)
    kind = _str(holder.get("type"))
    parameter = holder.get("parameter")
    if parameter is not None:
        parameter = _str(parameter)
    if kind == "user":
        return Holder(kind, None, _expanded_user(holder))
    if kind == "group" and parameter is not None:
        parameter = fold_group_name(parameter)
    return Holder(kind, parameter)


def parse_browse_grants(payload: object) -> tuple[Holder, ...]:
    """The ``BROWSE_PROJECTS`` holders of a permission scheme (see the module docstring)."""
    scheme = _dict(payload)
    if "permissions" not in scheme:
        raise unknown("a Jira permission scheme has no permissions listing")
    holders = []
    for raw in _list(scheme["permissions"]):
        grant = _dict(raw)
        if "holder" not in grant or "permission" not in grant:
            raise unknown("a Jira permission grant has no holder or permission")
        permission = _str(grant["permission"])
        holder = _holder(grant["holder"])
        if permission == BROWSE_PROJECTS:
            holders.append(holder)
    return tuple(holders)


def parse_role_actors(payload: object) -> Actors:
    """The actors of one project role (see the module docstring)."""
    role = _dict(payload)
    ident = role.get("id")
    if type(ident) is not int or ident < 0:
        raise unknown("a Jira project role has no numeric id")
    if "actors" not in role:
        raise unknown("a Jira project role has no actors listing")
    users: list[UserRef] = []
    groups: list[str] = []
    unrecognised = 0
    for raw in _list(role["actors"]):
        actor = _dict(raw)
        kind = _str(actor.get("type"))
        if kind == GROUP_ACTOR:
            groups.append(fold_group_name(_str(actor.get("name"))))
        elif kind == USER_ACTOR:
            users.append(UserRef("key", None))  # `name` is not documented as key or username
        else:
            unrecognised += 1
    return Actors(str(ident), tuple(users), tuple(groups), unrecognised)


def parse_comment_visibility(comment: object) -> Visibility:
    """The visibility of one comment, from the whole comment (see the module docstring)."""
    whole = _dict(comment)
    if "visibility" not in whole:
        return NO_VISIBILITY
    visibility = _dict(whole["visibility"])
    if not set(visibility) <= VISIBILITY_KEYS:
        raise unknown("a Jira comment visibility is not in the documented shape")
    kind, value = visibility.get("type"), visibility.get("value")
    if type(value) is not str or not value:
        raise unknown("a Jira comment visibility has no name")
    if kind == "group":
        return GroupVisibility(fold_group_name(value))
    if kind == "role":
        return RoleVisibility(None, value)
    raise unknown("a Jira comment visibility has an unknown type")


def _resolve(ref: UserRef, found: dict[str, UserLookup]) -> UserRef:
    if ref.by != "name" or type(ref.value) is not str or ref.value not in found:
        return ref  # unchanged: a name not in the lookup stays unresolved
    lookup = found[ref.value]
    return UserRef("key", lookup.key, lookup.active, lookup.read_at)


def _lookups(users: Sequence[UserLookup]) -> dict[str, UserLookup]:
    found: dict[str, UserLookup] = {}
    for raw in items(users):
        lookup = of_type(raw, UserLookup)
        name = text(lookup.name)
        if name in found:
            raise unknown("a username has two lookups")
        optional_text(lookup.key)
        optional_flag(lookup.active)
        utc_time(lookup.read_at)
        found[name] = lookup
    return found


@overload
def with_users(parsed: Actors, users: Sequence[UserLookup]) -> Actors: ...


@overload
def with_users(parsed: tuple[Holder, ...], users: Sequence[UserLookup]) -> tuple[Holder, ...]: ...


def with_users(
    parsed: tuple[Holder, ...] | Actors, users: Sequence[UserLookup]
) -> tuple[Holder, ...] | Actors:
    """``parsed`` with each by-username reference resolved through M06-6's lookup ``users``.

    A resolved reference becomes a by-key reference carrying the lookup's state and read time, which
    joins the evidence's ``read_at``; a lookup without a key leaves the user unresolved. A name the
    lookup does not hold is left as it is and drops in the mapping (``user_unresolved``).
    """
    try:
        return _with_users(parsed, users)
    except PermissionUnknown as error:
        failure = PermissionUnknown(*error.args)
    except Exception:
        failure = unknown("a Jira user lookup is not in the documented shape")
    raise failure  # outside the ``except`` block: nothing is chained (M06-6 criterion 14(f))


def _with_users(
    parsed: tuple[Holder, ...] | Actors, users: Sequence[UserLookup]
) -> tuple[Holder, ...] | Actors:
    found = _lookups(users)
    if type(parsed) is Actors:
        refs = tuple(_resolve(of_type(ref, UserRef), found) for ref in items(parsed.users))
        return Actors(parsed.role_id, refs, parsed.groups, parsed.unrecognised)
    holders = []
    for raw in items(parsed):
        holder = of_type(raw, Holder)
        user = holder.user
        if user is not None:
            user = _resolve(of_type(user, UserRef), found)
        holders.append(Holder(holder.type, holder.parameter, user))
    return tuple(holders)
