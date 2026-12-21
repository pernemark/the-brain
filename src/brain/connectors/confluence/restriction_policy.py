"""Parser of a Confluence Data Center view-restriction object (M06-1 criterion 8). Pure: no I/O.

The input is the decoded JSON of one item's restrictions by operation, as the Data Center content
restriction resource returns it: a map from operation key to a content restriction, each holding
``restrictions.user`` and ``restrictions.group`` listings (``results``, ``start``, ``limit``,
``size`` and ``_links``, with ``_links.next`` while more pages exist). The links and expansion keys
of the map itself (``_links``, ``_expandable``) are metadata, not operations.

- ``read`` is the view restriction; ``update`` (edit) does not restrict viewing and is ignored.
- A missing ``read``, any other operation key, or a value that is not a ``dict`` or ``list`` where
  the shape has one raises :class:`PermissionUnknown` (fixed text).
- A user entry (``type`` ``known``, ``unknown`` or ``user``) gives its ``userKey`` when that is
  exactly a ``str``, else a user without a key, with ``active=None``; :func:`with_user_states`
  sets the state. A group entry (``type`` ``group``) gives its folded ``name``. An ``anonymous``
  entry is ignored: an anonymous visitor never satisfies a restriction. Any other entry is counted
  as unknown and ignored, which only narrows.
- ``read`` with empty user and group results, both listings complete, is "no restriction".
- A listing is complete only when it is the first page (``start`` exactly the integer ``0``),
  reports no next link, and ``size`` equals the number of its results and is below ``limit``. A
  later page parsed alone would look unrestricted, so anything else is incomplete.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.connectors.confluence.access_model import (
    NO_RESTRICTION,
    Grants,
    NoRestriction,
    UserGrant,
    UserState,
    flag,
    items,
    of_type,
    text,
    unknown,
)
from brain.connectors.confluence.principal_policy import fold_group_name

OPERATIONS = ("read", "update")
METADATA_KEYS = ("_links", "_expandable")
USER_TYPES = ("known", "unknown", "user")


def _dict(value: object) -> dict[object, object]:
    if type(value) is not dict:
        raise unknown("a Confluence restriction object is not in the documented shape")
    return value


def _listing(
    restrictions: dict[object, object], key: str
) -> tuple[list[dict[object, object]], bool]:
    if key not in restrictions:
        raise unknown("a Confluence restriction object is not in the documented shape")
    listing = _dict(restrictions[key])
    if "results" not in listing or type(listing["results"]) is not list:
        raise unknown("a Confluence restriction object is not in the documented shape")
    results = [_dict(entry) for entry in listing["results"]]
    links = _dict(listing.get("_links", {}))
    size, limit, start = listing.get("size"), listing.get("limit"), listing.get("start")
    complete = (
        "next" not in links
        and type(start) is int
        and start == 0
        and type(size) is int
        and type(limit) is int
        and size == len(results)
        and size < limit
    )
    return results, complete


def parse_restrictions(payload: object) -> Grants | NoRestriction:
    """The view restriction of one item from its restriction object (see the module docstring)."""
    operations = _dict(payload)
    for key in operations:
        if key not in OPERATIONS and key not in METADATA_KEYS:
            raise unknown("a Confluence restriction object holds an unknown operation")
    if "read" not in operations:
        raise unknown("a Confluence restriction object has no read operation")
    read = _dict(operations["read"])
    if "operation" in read and read["operation"] != "read":
        raise unknown("a Confluence restriction object is not in the documented shape")
    if "restrictions" not in read:
        raise unknown("a Confluence restriction object is not in the documented shape")
    restrictions = _dict(read["restrictions"])
    user_results, users_complete = _listing(restrictions, "user")
    group_results, groups_complete = _listing(restrictions, "group")
    users: list[UserGrant] = []
    groups: list[str] = []
    ignored = 0
    for entry in user_results:
        kind = entry.get("type")
        if kind in USER_TYPES:
            key = entry.get("userKey")
            users.append(UserGrant(key if type(key) is str else None, None))
        elif kind != "anonymous":
            ignored += 1
    for entry in group_results:
        name = entry.get("name")
        if entry.get("type") == "group" and type(name) is str:
            groups.append(fold_group_name(name))
        else:
            ignored += 1
    complete = users_complete and groups_complete
    if not user_results and not group_results and complete:
        return NO_RESTRICTION
    return Grants(tuple(users), tuple(groups), complete, ignored)


def with_user_states(
    restriction: Grants | NoRestriction, states: Sequence[UserState]
) -> Grants | NoRestriction:
    """``restriction`` with each listed user's ``active`` taken from ``states`` (by ``userKey``).

    A key given twice raises :class:`PermissionUnknown`, as the mapping's own check does."""
    if type(restriction) is NoRestriction:
        return restriction
    grants = of_type(restriction, Grants)
    by_key: dict[str, bool] = {}
    for raw in items(states):
        state = of_type(raw, UserState)
        key = text(state.key)
        if key in by_key:
            raise unknown("a user has two states")
        by_key[key] = flag(state.active)
    users = tuple(
        UserGrant(user.key, by_key.get(user.key, user.active)) if user.key is not None else user
        for user in (of_type(raw, UserGrant) for raw in items(grants.users))
    )
    return Grants(users, grants.groups, grants.complete, grants.unknown_entries)
