"""The Confluence Cloud permission mapping (M06-14, spec D1, D5, D13). Pure: no I/O.

Who may read an item is the intersection of levels: the space level and one level for each node of
the chain (what stands above the page or blog post, and it) whose own restriction state is
``VIEW_RESTRICTED``. An edit restriction adds none. An attachment has the levels of what holds it.
Within a level, holders are a union.

The space level follows the site's role mode (decision 3): before roles, the entries with ``read``
on ``space`` for a user or a group; with roles, the assignments whose role holds exactly
``read/space``, the access class ``all-licensed-users`` giving ``licensed``. During the change, or
with another word or none, the call raises. The vendor's documentation gives no answer that says
"this site has no roles", so none is read as that.

Evidence is a union of principals, so only **sound** principals are emitted:

- ``licensed``, when every level is satisfied by it (only the space level names it);
- a group, when it is listed at every level. ``licensed`` does not satisfy a level for a group: a
  guest is in groups and is not licensed (decision 7);
- a user, when every answer about the account says ``active`` and ``atlassian``, no emitted
  principal covers it, and at every level it is listed directly, or is in the member list of a group
  listed there, or the level holds ``licensed`` and the account is known to be no guest.

Never ``public`` (decision 5). That a non-guest holds a Confluence licence is not in the source's
user data: the identity mapping gives no ``confluencecloud`` principal to an account without
access (decision 11).

Fail closed: leaving out a principal only narrows and marks the result inexact with a fixed
reason. A level is never left out: an unknown restriction state, a list that was not read, an
empty list that was not read to its end, a space or content that is not mapped, more than 1000
nodes above or more than 10,000 principals raise :class:`PermissionUnknown`; a gone item raises
:class:`ItemGone`. A level whose entries all drop stays, and nobody satisfies it. All error text
is fixed.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from brain.connectors.confluencecloud.access_check import (
    Checked,
    CheckedNode,
    CheckedSpace,
    Entries,
    Facts,
    checked,
)
from brain.connectors.confluencecloud.access_model import (
    ACCESS_CLASS,
    GROUP,
    LICENSED_CLASS,
    PRE_ROLES,
    RESTRICTION_STATES,
    ROLES,
    USER,
    VIEW_PERMISSION,
    AccessInput,
    unknown,
)
from brain.connectors.confluencecloud.principal_policy import (
    group_principal,
    licensed_principal,
    user_principal,
)
from brain.core.connector_api import ItemGone, PermissionEvidence, Principal

MAX_PRINCIPALS = 10_000
MAPPED_STATUS = "current"
GONE_STATUSES = ("trashed", "deleted", "draft")
SPACE_TYPES = ("global", "collaboration")
VIEW_RESTRICTED = "VIEW_RESTRICTED"

# The closed set of reasons a result is inexact.
ACCOUNT_STATE_UNKNOWN = "account_state_unknown"
MEMBERSHIP_UNKNOWN = "membership_unknown"
LISTING_INCOMPLETE = "listing_incomplete"
ID_UNREPRESENTABLE = "id_unrepresentable"
ENTRY_UNKNOWN = "entry_unknown"
REASONS = frozenset(
    {
        ACCOUNT_STATE_UNKNOWN,
        MEMBERSHIP_UNKNOWN,
        LISTING_INCOMPLETE,
        ID_UNREPRESENTABLE,
        ENTRY_UNKNOWN,
    }
)
_NO_FACTS = Facts(None, None, None)


@dataclass(frozen=True, repr=False)
class AccessResult:
    """The evidence, whether it is exact, and the inexact reasons with their counts."""

    evidence: PermissionEvidence
    exact: bool
    reasons: tuple[tuple[str, int], ...] = field(default=())

    def __repr__(self) -> str:
        return f"<AccessResult {len(self.evidence.principals)} principals exact={self.exact}>"


@dataclass(frozen=True, repr=False)
class Level:
    users: frozenset[str]
    groups: frozenset[str]
    licensed: bool = False

    def __repr__(self) -> str:
        return f"<Level {len(self.users)} users {len(self.groups)} groups>"


def _statuses(given: Checked) -> None:
    statuses = [given.content_status]
    if given.attachment_status is not None:
        statuses.append(given.attachment_status)
    if any(status in GONE_STATUSES for status in statuses):
        raise ItemGone("the Confluence item is trashed, deleted or a draft")
    if any(status != MAPPED_STATUS for status in statuses):
        raise unknown("the Confluence item has a status that is not mapped")
    if given.space.status != MAPPED_STATUS or given.space.type not in SPACE_TYPES:
        raise unknown("the Confluence space is of a type or status that is not mapped")


def _read[T](listing: Entries[T] | None, reasons: Counter[str]) -> tuple[T, ...]:
    """The entries of a list that must have been read; a cut list that shows nothing is unread."""
    if listing is None or (not listing.complete and not listing.entries):
        raise unknown("a Confluence list the decision needs was not read")
    reasons[LISTING_INCOMPLETE] += 0 if listing.complete else 1
    return listing.entries


def _level(holders: list[tuple[str, str | None]], reasons: Counter[str]) -> Level:
    """The level of ``holders``. An access class other than all licensed users, and a kind or an
    id that is missing or unknown, name nobody."""
    users: set[str] = set()
    groups: set[str] = set()
    licensed = False
    for kind, ident in holders:
        if kind == USER and ident:
            users.add(ident)
        elif kind == GROUP and ident:
            groups.add(ident)
        elif kind == ACCESS_CLASS:
            licensed = licensed or ident == LICENSED_CLASS
        else:
            reasons[ENTRY_UNKNOWN] += 1
    return Level(frozenset(users), frozenset(groups), licensed)


def _space_level(space: CheckedSpace, reasons: Counter[str]) -> Level:
    holders: list[tuple[str, str | None]] = []
    if space.mode == PRE_ROLES:
        for kind, ident, operation, target in _read(space.permissions, reasons):
            # An entry for a role is dropped: before roles it cannot be resolved to accounts.
            if operation == "read" and target == "space" and kind in (USER, GROUP):
                holders.append((kind, ident))
    elif space.mode == ROLES:
        if space.roles is None:
            raise unknown("a Confluence list the decision needs was not read")
        viewing = {
            role for role, permissions in space.roles.entries if VIEW_PERMISSION in permissions
        }
        listed = {role for role, _ in space.roles.entries}
        for kind, ident, role in _read(space.assignments, reasons):
            if role in viewing:
                holders.append((kind, ident))
            elif role not in listed:
                reasons[ENTRY_UNKNOWN] += 1
    else:
        raise unknown("the Confluence space role mode does not say which permissions hold")
    return _level(holders, reasons)


def _restriction_levels(chain: tuple[CheckedNode, ...], reasons: Counter[str]) -> list[Level]:
    levels = []
    for node in chain:
        if node.state not in RESTRICTION_STATES:
            raise unknown("a Confluence restriction state is missing or unknown")
        if node.state != VIEW_RESTRICTED:
            continue
        holders = list(_read(node.readers, reasons))
        # Only users and groups can be named in a restriction.
        reasons[ENTRY_UNKNOWN] += sum(1 for kind, _ in holders if kind not in (USER, GROUP))
        level = _level([h for h in holders if h[0] in (USER, GROUP)], reasons)
        levels.append(level)
    return levels


def _listed(ident: str, level: Level, memberships: dict[str, tuple[frozenset[str], bool]]) -> bool:
    if ident in level.users:
        return True
    return any(group in memberships and ident in memberships[group][0] for group in level.groups)


def _principals(given: Checked, levels: list[Level], reasons: Counter[str]) -> set[Principal]:
    emitted: set[Principal] = set()
    licensed = False
    if all(level.licensed for level in levels):
        principal = licensed_principal(given.instance)
        if principal is None:
            reasons[ID_UNREPRESENTABLE] += 1
        else:
            emitted.add(principal)
            licensed = True
    sound = frozenset.intersection(*(level.groups for level in levels))
    covered: set[str] = set()
    for group in sorted(sound):
        principal = group_principal(given.instance, group)
        if principal is None:
            reasons[ID_UNREPRESENTABLE] += 1
            continue
        emitted.add(principal)
        covered |= given.memberships.get(group, (frozenset(), True))[0]
    for group in sorted({g for level in levels for g in level.groups} - sound):
        if group not in given.memberships:
            reasons[MEMBERSHIP_UNKNOWN] += 1
        elif not given.memberships[group][1]:
            reasons[LISTING_INCOMPLETE] += 1
    candidates = {ident for level in levels for ident in level.users}
    candidates |= {ident for members, _ in given.memberships.values() for ident in members}
    for ident in sorted(candidates - covered):
        if not ident:
            continue
        facts = given.accounts.get(ident, _NO_FACTS)
        if licensed and facts.guest is False:
            continue
        if not all(
            _listed(ident, level, given.memberships) or (level.licensed and facts.guest is False)
            for level in levels
        ):
            # A level that only `licensed` could open, and nothing says whether this is a guest.
            if facts.guest is None and any(level.licensed for level in levels):
                reasons[ACCOUNT_STATE_UNKNOWN] += 1
            continue
        if facts.active is not True or facts.atlassian is not True:
            reasons[ACCOUNT_STATE_UNKNOWN] += (
                1 if facts.active is None or facts.atlassian is None else 0
            )
            continue
        principal = user_principal(given.instance, ident)
        if principal is None:
            reasons[ID_UNREPRESENTABLE] += 1
            continue
        emitted.add(principal)
    return emitted


def _named_levels(value: AccessInput) -> list[Level]:
    given = checked(value)
    reasons: Counter[str] = Counter()
    restrictions = _restriction_levels(given.chain, reasons)
    return [_space_level(given.space, reasons), *restrictions]


def named_groups(value: AccessInput) -> tuple[str, ...]:
    """The groups that some level names and not every level does, sorted: those whose members
    decide which users are let in (M06-15 reads them)."""
    levels = _named_levels(value)
    sound = frozenset.intersection(*(level.groups for level in levels))
    return tuple(sorted(frozenset[str]().union(*(level.groups for level in levels)) - sound))


def named_users(value: AccessInput) -> tuple[str, ...]:
    """The accounts that some level names directly, sorted."""
    levels = _named_levels(value)
    return tuple(sorted(frozenset[str]().union(*(level.users for level in levels))))


def map_access(value: AccessInput) -> AccessResult:
    """The permission evidence of one Confluence Cloud item (see the module docstring)."""
    given = checked(value)
    _statuses(given)
    reasons: Counter[str] = Counter()
    restrictions = _restriction_levels(given.chain, reasons)
    space = _space_level(given.space, reasons)
    principals = _principals(given, [space, *restrictions], reasons)
    if len(principals) > MAX_PRINCIPALS:
        raise unknown("a Confluence item has more than 10,000 principals")
    counts = tuple(sorted((reason, count) for reason, count in reasons.items() if count))
    evidence = PermissionEvidence(frozenset(principals), given.read_at)
    return AccessResult(evidence=evidence, exact=not counts, reasons=counts)
