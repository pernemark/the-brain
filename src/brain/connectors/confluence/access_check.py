"""Checks an :class:`AccessInput` and turns it into plain checked values (M06-1 criterion 2).

Every field is read and checked here, once, before the mapping uses it: exact types, exact times,
folded group names, the shape of the page tree (no duplicate node, the item not among its own
ancestors, every node in the space, a blog post without ancestors, an attachment or comment with a
page or blog post container). Any failure, an attribute that cannot be read included, raises
:class:`PermissionUnknown` with fixed text and no chained exception. Statuses are checked by the
mapping, which decides between ``ItemGone`` and ``PermissionUnknown``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from brain.connectors.confluence.access_model import (
    CONTAINER_TYPES,
    CONTENT_TYPES,
    AccessInput,
    Grants,
    Membership,
    Node,
    NoRestriction,
    SiteAnonymous,
    Space,
    UserGrant,
    UserState,
    flag,
    folded,
    items,
    of_type,
    optional_flag,
    text,
    unknown,
    utc_time,
)
from brain.core.connector_api import PermissionUnknown

MAX_ANCESTORS = 1000
# The instance key's alphabet: printable ASCII without `/` (it ends the key in an id) or `,`.
_INSTANCE = re.compile(r"[!-+\--.0-~]{1,128}")


@dataclass(frozen=True, repr=False)
class Level:
    """One checked listing: users as (key, state), folded groups, completeness."""

    users: tuple[tuple[str | None, bool | None], ...]
    groups: frozenset[str]
    complete: bool
    unknown_entries: int

    def __repr__(self) -> str:
        return f"<Level {len(self.users)} users {len(self.groups)} groups>"


@dataclass(frozen=True, repr=False)
class CheckedNode:
    type: str
    status: str
    restriction: Level | NoRestriction | None

    def __repr__(self) -> str:
        return "<CheckedNode>"


@dataclass(frozen=True, repr=False)
class Checked:
    instance: str
    space_status: str
    space_level: Level
    space_anonymous: bool
    site_anonymous: bool | None
    content: CheckedNode
    container: CheckedNode | None
    ancestors: tuple[CheckedNode, ...]
    memberships: dict[str, tuple[frozenset[str], bool]]
    states: dict[str, bool]
    read_at: datetime

    def __repr__(self) -> str:
        return f"<Checked {len(self.ancestors)} ancestors>"


def _level(value: object) -> Level:
    grants = of_type(value, Grants)
    users = []
    for raw in items(grants.users):
        user = of_type(raw, UserGrant)
        key = None if user.key is None else text(user.key)
        users.append((key, optional_flag(user.active)))
    groups = frozenset(folded(name) for name in items(grants.groups))
    count = grants.unknown_entries
    if type(count) is not int or count < 0:
        raise unknown("an unknown-entry count of the permission input is not a count")
    return Level(tuple(users), groups, flag(grants.complete), count)


def _node(value: object, space_key: str, times: list[datetime], seen: set[str]) -> CheckedNode:
    node = of_type(value, Node)
    ident = text(node.id)
    if ident in seen:
        raise unknown("a node appears twice in the page tree")
    seen.add(ident)
    kind = text(node.type)
    if kind not in CONTENT_TYPES:
        raise unknown("a node has an unknown content type")
    status = text(node.status)
    if text(node.space_key) != space_key:
        raise unknown("a node of the page tree is in another space")
    raw = node.restriction
    restriction: Level | NoRestriction | None
    if raw is None:
        restriction = None
    elif type(raw) is NoRestriction:
        restriction = raw
    else:
        restriction = _level(raw)
    times.append(utc_time(node.read_at))
    return CheckedNode(kind, status, restriction)


def _memberships(value: object, times: list[datetime]) -> dict[str, tuple[frozenset[str], bool]]:
    found: dict[str, tuple[frozenset[str], bool]] = {}
    for raw in items(value):
        listing = of_type(raw, Membership)
        group = folded(listing.group)
        if group in found:
            raise unknown("a group has two membership listings")
        members = frozenset(text(key) for key in items(listing.members))
        found[group] = (members, flag(listing.complete))
        times.append(utc_time(listing.read_at))
    return found


def _states(value: object, times: list[datetime]) -> dict[str, bool]:
    found: dict[str, bool] = {}
    for raw in items(value):
        state = of_type(raw, UserState)
        key = text(state.key)
        if key in found:
            raise unknown("a user has two states")
        found[key] = flag(state.active)
        times.append(utc_time(state.read_at))
    return found


def _tree(
    given: AccessInput, space_key: str, times: list[datetime]
) -> tuple[CheckedNode, CheckedNode | None, tuple[CheckedNode, ...]]:
    seen: set[str] = set()
    raw_ancestors = items(given.ancestors)
    if len(raw_ancestors) > MAX_ANCESTORS:
        raise unknown("the page tree has more than 1000 ancestors")
    ancestors = tuple(_node(raw, space_key, times, seen) for raw in raw_ancestors)
    if any(node.type != "page" for node in ancestors):
        raise unknown("an ancestor is not a page")
    container = None if given.container is None else _node(given.container, space_key, times, seen)
    content = _node(given.content, space_key, times, seen)
    holder = content if container is None else container
    if content.type in CONTAINER_TYPES:
        if container is not None:
            raise unknown("a page or blog post has a container")
    elif container is None or container.type not in CONTAINER_TYPES:
        raise unknown("an attachment or comment has no page or blog post container")
    if holder.type == "blogpost" and ancestors:
        raise unknown("a blog post has ancestors")
    return content, container, ancestors


def _checked(value: object) -> Checked:
    given = of_type(value, AccessInput)
    instance = text(given.instance)
    if _INSTANCE.fullmatch(instance) is None:
        raise unknown("the instance key is not a valid instance key")
    space = of_type(given.space, Space)
    site = of_type(given.site, SiteAnonymous)
    space_key = text(space.key)
    times = [utc_time(space.read_at), utc_time(site.read_at)]
    space_level = _level(space.grants)
    content, container, ancestors = _tree(given, space_key, times)
    return Checked(
        instance=instance,
        space_status=text(space.status),
        space_level=space_level,
        space_anonymous=flag(space.anonymous),
        site_anonymous=optional_flag(site.enabled),
        content=content,
        container=container,
        ancestors=ancestors,
        memberships=_memberships(given.memberships, times),
        states=_states(given.user_states, times),
        read_at=min(times),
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
