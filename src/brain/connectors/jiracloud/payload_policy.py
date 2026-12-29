"""Parsers of the Jira Cloud REST shapes that name who holds a permission (M06-11). Pure.

The shapes, as the public "Jira Cloud platform REST API" documentation (versions 2 and 3) gives
them:

- **Permission scheme** ("Get permission scheme", with its permissions expanded): an object whose
  ``permissions`` is a list of grants ``{"holder", "permission"}``. Only grants whose
  ``permission`` is exactly ``BROWSE_PROJECTS`` are kept.
- **Members of an issue security level** ("Get issue security level members"): one page whose
  ``values`` is a list of ``{"id", "issueSecurityLevelId", "holder"}``; the members of the level
  asked for are kept. The caller reads the pages to their end.
- A **holder** is ``{"type", "parameter", "value", "expand"}`` plus, when expanded, ``user``,
  ``group``, ``projectRole``, ``field`` or ``applicationRole``. The documentation recommends
  ``value``: ``parameter`` is never read in its place, because for a group it can be the name. A
  holder with a ``parameter`` and no ``value``, and one whose ``value`` and expanded object name
  two ids, is unusable, and so is an ``applicationRole`` whose expanded object is there without a
  ``key``. A ``user`` holder of a level member list without ``value`` takes
  ``user.accountId``.
- **Project role** ("Get project role for project"): ``{"id", "actors"}``; an actor has ``type``
  ``atlassian-group-role-actor`` (``actorGroup.groupId``) or ``atlassian-user-role-actor``
  (``actorUser.accountId``). Its ``name`` and ``displayName`` are not read.
- **Comment**: an optional ``visibility`` ``{"type", "value", "identifier"}``. A group is named by
  ``identifier`` (the group id); ``value`` is its name and is not used for a group. A role is named
  by ``value``. No ``visibility`` key means no restriction, for the whole comment only.
- **Group members** ("Get users from groups": a page's ``values``) and **user** ("Get user"):
  ``accountId``, ``accountType``, ``active``.

Anything outside these shapes raises :class:`PermissionUnknown` with fixed text.
"""

from __future__ import annotations

from brain.connectors.jiracloud.access_model import (
    NO_VISIBILITY,
    Actors,
    GroupVisibility,
    Holder,
    RoleVisibility,
    UserRef,
    Visibility,
)
from brain.connectors.jiracloud.value_check import MAX_LISTING, unknown

BROWSE_PROJECTS = "BROWSE_PROJECTS"
GROUP_ACTOR = "atlassian-group-role-actor"
USER_ACTOR = "atlassian-user-role-actor"
VISIBILITY_KEYS = frozenset({"type", "value", "identifier"})
# The expanded object of each holder type, and the field of it that holds the same id as ``value``.
EXPANDED = (
    ("user", "user", "accountId"),
    ("group", "group", "groupId"),
    ("projectRole", "projectRole", "id"),
    ("userCustomField", "field", "id"),
    ("groupCustomField", "field", "id"),
    ("applicationRole", "applicationRole", "key"),
)
_SHAPE = "a Jira payload is not in the documented shape"


def _dict(value: object) -> dict[object, object]:
    if type(value) is not dict:
        raise unknown(_SHAPE)
    return value


def _list(value: object) -> list[object]:
    if type(value) is not list:
        raise unknown(_SHAPE)
    if len(value) > MAX_LISTING:
        raise unknown("a Jira payload listing has more than 100,000 entries")
    return value


def _str(value: object) -> str:
    if type(value) is not str:
        raise unknown(_SHAPE)
    return value


def _optional_str(value: object) -> str | None:
    return None if value is None else _str(value)


def _id(value: object) -> str | None:
    """A numeric or text id as text; None when absent."""
    if value is None:
        return None
    if type(value) is int:
        return str(value)
    return _str(value)


def _account(raw: object) -> UserRef:
    """The account of a user object: its id (None when not given), state and type."""
    user = _dict(raw)
    ident = user.get("accountId")
    active = user.get("active")
    kind = user.get("accountType")
    return UserRef(
        ident if type(ident) is str else None,
        active if type(active) is bool else None,
        kind if type(kind) is str else None,
    )


def _holder(raw: object, *, level_member: bool) -> Holder:
    holder = _dict(raw)
    kind = _str(holder.get("type"))
    value = _optional_str(holder.get("value"))
    found: str | None = None
    account: UserRef | None = None
    for holder_type, key, field in EXPANDED:
        if kind == holder_type and holder.get(key) is not None:
            found = _id(_dict(holder[key]).get(field))
            if kind == "user":
                account = _account(holder[key])
    # An application object that is there and names no key (null too) could not be read: never the
    # documented "any user" grant, whatever else the holder carries (M06-12 decision 11).
    unread = kind == "applicationRole" and kind in holder and found is None
    if unread or (value is not None and found is not None and value != found):
        return Holder(kind, unusable=True)
    if kind == "user":
        ident = value
        if ident is None and level_member:
            ident = found
        if ident is None:
            return Holder(kind, unusable=True)
        if account is None:
            account = UserRef(ident)
        else:  # what the expanded object says about the account's state still counts
            account = UserRef(ident, account.active, account.account_type)
        return Holder(kind, None, account)
    # Without a value an ``applicationRole`` means every user: never when something else names it.
    if value is None and (holder.get("parameter") is not None or found is not None):
        return Holder(kind, unusable=True)
    return Holder(kind, value)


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
        holder = _holder(grant["holder"], level_member=False)
        if permission == BROWSE_PROJECTS:
            holders.append(holder)
    return tuple(holders)


def parse_level_members(payload: object, level_id: str) -> tuple[Holder, ...]:
    """The holders of the security level ``level_id`` on one page of a scheme's level members."""
    page = _dict(payload)
    if "values" not in page or type(level_id) is not str:
        raise unknown("a Jira security level member page is not in the documented shape")
    holders = []
    for raw in _list(page["values"]):
        member = _dict(raw)
        level = _id(member.get("issueSecurityLevelId"))
        if level is None or "holder" not in member:
            raise unknown("a Jira security level member has no level or holder")
        holder = _holder(member["holder"], level_member=True)
        if level == level_id:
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
        if kind == GROUP_ACTOR and actor.get("actorGroup") is not None:
            group = _optional_str(_dict(actor["actorGroup"]).get("groupId"))
            if group is None:
                unrecognised += 1
            else:
                groups.append(group)
        elif kind == USER_ACTOR:
            user = actor.get("actorUser")
            users.append(UserRef(None) if user is None else _account(user))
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
    kind = visibility.get("type")
    if kind == "group":
        return GroupVisibility(_optional_str(visibility.get("identifier")))
    if kind == "role":
        name = visibility.get("value")
        if type(name) is not str or not name:
            raise unknown("a Jira comment visibility has no role name")
        return RoleVisibility(None, name)
    raise unknown("a Jira comment visibility has an unknown type")


def parse_group_members(payload: object) -> tuple[UserRef, ...]:
    """The accounts on one page of a group's members. The caller reads the pages to their end."""
    page = _dict(payload)
    if "values" not in page:
        raise unknown("a Jira group member page has no values")
    return tuple(_account(raw) for raw in _list(page["values"]))


def parse_user(payload: object) -> UserRef:
    """One account as "Get user" gives it; an answer without an ``accountId`` is refused."""
    account = _account(payload)
    if account.value is None:
        raise unknown("a Jira user has no accountId")
    return account
