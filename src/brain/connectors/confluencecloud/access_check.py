"""Checks an :class:`AccessInput` and turns it into plain checked values (M06-14 criterion 2).

Every field is read and checked here, once: exact types (``type(x) is str``, ``is bool``, ``tuple``
or ``list``, never a subclass), exact times ("Connector items" rule 14) and the shape of the chain
(no node twice, only types that can be read above the item, nothing above a blog post). Any
failure, an attribute that cannot be read included, raises :class:`PermissionUnknown` with fixed
text and no chained exception. Statuses, the role mode and restriction states are judged by the
mapping.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from brain.connectors.confluencecloud.access_model import (
    ANCESTOR_TYPES,
    CONTENT_TYPES,
    AccessInput,
    Account,
    Holder,
    Listing,
    Membership,
    Node,
    Role,
    RoleAssignment,
    Space,
    SpaceEntry,
    unknown,
)
from brain.connectors.confluencecloud.access_values import (
    flag,
    items,
    of_type,
    optional_text,
    text,
    utc_time,
)
from brain.core.connector_api import PermissionUnknown

MAX_ANCESTORS = 1000
# The instance key's alphabet: printable ASCII without `/` (it ends the key in an id) or `,`.
_INSTANCE = re.compile(r"[!-+\--.0-~]{1,128}")


@dataclass(frozen=True, repr=False)
class Entries[T]:
    """One checked list."""

    entries: tuple[T, ...]
    complete: bool

    def __repr__(self) -> str:
        return f"<Entries {len(self.entries)}>"


@dataclass(frozen=True, repr=False)
class CheckedNode:
    state: str | None
    readers: Entries[tuple[str, str | None]] | None

    def __repr__(self) -> str:
        return "<CheckedNode>"


@dataclass(frozen=True, repr=False)
class CheckedSpace:
    type: str
    status: str
    mode: str | None
    permissions: Entries[tuple[str, str | None, str, str]] | None
    assignments: Entries[tuple[str, str | None, str]] | None
    roles: Entries[tuple[str, frozenset[str]]] | None

    def __repr__(self) -> str:
        return "<CheckedSpace>"


@dataclass(frozen=True, repr=False)
class Facts:
    """What every answer about one account says together: True only where one says so and none
    says otherwise."""

    active: bool | None
    atlassian: bool | None
    guest: bool | None

    def __repr__(self) -> str:
        return "<Facts>"


@dataclass(frozen=True, repr=False)
class Checked:
    instance: str
    space: CheckedSpace
    content_status: str
    attachment_status: str | None
    chain: tuple[CheckedNode, ...]  # what stands above, top first, then the page or blog post
    memberships: dict[str, tuple[frozenset[str], bool]]
    accounts: dict[str, Facts]
    read_at: datetime

    def __repr__(self) -> str:
        return f"<Checked chain of {len(self.chain)}>"


def _listing[T](value: object, entry: Callable[[object], T]) -> Entries[T] | None:
    if value is None:
        return None
    listing = of_type(value, Listing)
    return Entries(tuple(entry(raw) for raw in items(listing.entries)), flag(listing.complete))


def _holder(value: object) -> tuple[str, str | None]:
    holder = of_type(value, Holder)
    return text(holder.kind), optional_text(holder.id)


def _space_entry(value: object) -> tuple[str, str | None, str, str]:
    entry = of_type(value, SpaceEntry)
    return (*_holder(entry.holder), text(entry.operation), text(entry.target))


def _assignment(value: object) -> tuple[str, str | None, str]:
    assignment = of_type(value, RoleAssignment)
    return (*_holder(assignment.holder), text(assignment.role_id))


def _role(value: object) -> tuple[str, frozenset[str]]:
    role = of_type(value, Role)
    return text(role.id), frozenset(text(word) for word in items(role.permissions))


def _space(value: object, times: list[datetime]) -> CheckedSpace:
    space = of_type(value, Space)
    times.append(utc_time(space.read_at))
    roles = _listing(space.roles, _role)
    if roles is not None and len({ident for ident, _ in roles.entries}) != len(roles.entries):
        raise unknown("a space role is listed twice")
    return CheckedSpace(
        type=text(space.type),
        status=text(space.status),
        mode=optional_text(space.mode),
        permissions=_listing(space.permissions, _space_entry),
        assignments=_listing(space.assignments, _assignment),
        roles=roles,
    )


def _node(
    value: object, types: tuple[str, ...], times: list[datetime], seen: set[str]
) -> tuple[str, CheckedNode]:
    node = of_type(value, Node)
    ident = text(node.id)
    if ident in seen:
        raise unknown("a node appears twice in the chain above the item")
    seen.add(ident)
    kind = text(node.type)
    if kind not in types:
        raise unknown("a node of the chain has a type that cannot be read")
    times.append(utc_time(node.read_at))
    return kind, CheckedNode(optional_text(node.state), _listing(node.readers, _holder))


def _chain(given: AccessInput, times: list[datetime]) -> tuple[CheckedNode, ...]:
    seen: set[str] = set()
    above = items(given.ancestors)
    if len(above) > MAX_ANCESTORS:
        raise unknown("more than 1000 nodes stand above the item")
    if flag(given.reaches_top) is not True:
        raise unknown("the list of what stands above the item does not reach the top")
    nodes = [_node(raw, ANCESTOR_TYPES, times, seen)[1] for raw in above]
    kind, content = _node(given.content, CONTENT_TYPES, times, seen)
    if kind == "blogpost" and nodes:
        raise unknown("a blog post has something above it")
    return (*nodes, content)


def _memberships(value: object, times: list[datetime]) -> dict[str, tuple[frozenset[str], bool]]:
    found: dict[str, tuple[frozenset[str], bool]] = {}
    for raw in items(value):
        listing = of_type(raw, Membership)
        group = text(listing.group)
        if group in found:
            raise unknown("a group has two membership listings")
        members = frozenset(text(key) for key in items(listing.members))
        found[group] = (members, flag(listing.complete))
        times.append(utc_time(listing.read_at))
    return found


def _all(said: list[bool]) -> bool | None:
    return all(said) if said else None


def _accounts(value: object, times: list[datetime]) -> dict[str, Facts]:
    statuses: dict[str, list[bool]] = {}
    types: dict[str, list[bool]] = {}
    guests: dict[str, list[bool]] = {}
    for raw in items(value):
        account = of_type(raw, Account)
        ident = text(account.id)
        said_status, said_type = optional_text(account.status), optional_text(account.type)
        guest = None if account.guest is None else flag(account.guest)
        times.append(utc_time(account.read_at))
        statuses.setdefault(ident, [])
        types.setdefault(ident, [])
        guests.setdefault(ident, [])
        if said_status is not None:
            statuses[ident].append(said_status == "active")
        if said_type is not None:
            types[ident].append(said_type == "atlassian")
        if guest is not None:
            guests[ident].append(guest)
    return {
        ident: Facts(
            _all(statuses[ident]),
            _all(types[ident]),
            any(guests[ident]) if guests[ident] else None,
        )
        for ident in statuses
    }


def _checked(value: object) -> Checked:
    given = of_type(value, AccessInput)
    instance = text(given.instance)
    if _INSTANCE.fullmatch(instance) is None:
        raise unknown("the instance key is not a valid instance key")
    times: list[datetime] = []
    space = _space(given.space, times)
    chain = _chain(given, times)
    return Checked(
        instance=instance,
        space=space,
        content_status=text(given.content_status),
        attachment_status=optional_text(given.attachment_status),
        chain=chain,
        memberships=_memberships(given.memberships, times),
        accounts=_accounts(given.accounts, times),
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
