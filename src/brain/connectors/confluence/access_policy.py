"""The Confluence Data Center permission mapping (M06-1, spec D1, D5, D13). Pure: no I/O.

Who may read an item is the intersection of levels (decision 1): the space level (grants of the
space's view permission) and one level for each node of the chain (ancestors root first, the
container of an attachment or comment, the item) that has a view (``read``) restriction. Edit
restrictions are not part of the input. Within a level, grants are a union.

Evidence is a union of principals, so only **sound** principals are emitted, whose every holder
passes every level:

- a group, when its folded name is listed at every level;
- a user, when it is known to be active, has a non-empty ``userKey`` (an empty one counts as
  missing, ``user_key_missing``), is not a listed member of an emitted
  group, and at every level is listed directly or in the membership data of a group listed there.

``public`` alone is emitted when the site-wide anonymous setting is known to be on, the space
grants view to anonymous and no node has a view restriction (decision 4).

Fail closed (decision 2): leaving out a principal only narrows, and marks the result inexact with a
fixed reason. A level is never left out: a restriction whose state is unknown, an incomplete empty
listing (of a restriction or of the space grants), a status that is not known, more than 1000
ancestors or more than 10,000 principals raise :class:`PermissionUnknown`; a gone item raises
:class:`ItemGone`. A level whose entries all drop (users without a key, entries of an unknown type,
an anonymous entry the parser ignored) stays, and nobody satisfies it. All error text is fixed.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from brain.connectors.confluence.access_check import Checked, CheckedNode, Level, checked
from brain.connectors.confluence.access_model import AccessInput, unknown
from brain.connectors.confluence.principal_policy import group_principal, user_principal
from brain.core.connector_api import PUBLIC, ItemGone, PermissionEvidence, Principal

MAX_PRINCIPALS = 10_000
MAPPED_STATUSES = ("current", "archived")
GONE_STATUSES = ("trashed", "deleted", "draft")

# The closed set of reasons a result is inexact.
USER_STATE_UNKNOWN = "user_state_unknown"
USER_KEY_MISSING = "user_key_missing"
MEMBERSHIP_UNKNOWN = "membership_unknown"
LISTING_INCOMPLETE = "listing_incomplete"
ID_UNREPRESENTABLE = "id_unrepresentable"
ANONYMOUS_UNKNOWN = "anonymous_unknown"
ENTRY_UNKNOWN = "entry_unknown"
REASONS = frozenset(
    {
        USER_STATE_UNKNOWN,
        USER_KEY_MISSING,
        MEMBERSHIP_UNKNOWN,
        LISTING_INCOMPLETE,
        ID_UNREPRESENTABLE,
        ANONYMOUS_UNKNOWN,
        ENTRY_UNKNOWN,
    }
)


@dataclass(frozen=True, repr=False)
class AccessResult:
    """The evidence, whether it is exact, and the inexact reasons with their counts."""

    evidence: PermissionEvidence
    exact: bool
    reasons: tuple[tuple[str, int], ...] = field(default=())

    def __repr__(self) -> str:
        return f"<AccessResult {len(self.evidence.principals)} principals exact={self.exact}>"


def _statuses(given: Checked) -> None:
    for node in (given.content, given.container):
        if node is not None and node.status in GONE_STATUSES:
            raise ItemGone("the Confluence item is trashed, deleted or a draft")
    if given.space_status not in MAPPED_STATUSES:
        raise unknown("the Confluence space has an unknown status")
    for node in (given.content, given.container, *given.ancestors):
        if node is not None and node.status not in MAPPED_STATUSES:
            raise unknown("a Confluence node has an unknown status")


def _restriction_levels(chain: tuple[CheckedNode, ...]) -> list[Level]:
    levels = []
    for node in chain:
        restriction = node.restriction
        if restriction is None:
            raise unknown("a Confluence node's view restriction state is unknown")
        if type(restriction) is not Level:
            continue  # NoRestriction: the checked node holds nothing else
        empty = not restriction.users and not restriction.groups and not restriction.unknown_entries
        if empty and not restriction.complete:
            raise unknown("a Confluence view restriction listing is incomplete and empty")
        levels.append(restriction)
    return levels


def _space_level(level: Level) -> Level:
    if not level.complete and not level.users and not level.groups and not level.unknown_entries:
        raise unknown("a Confluence space permission listing is incomplete and empty")
    return level


def _qualifies(key: str, level: Level, memberships: dict[str, tuple[frozenset[str], bool]]) -> bool:
    if any(listed == key for listed, _ in level.users):
        return True
    return any(group in memberships and key in memberships[group][0] for group in level.groups)


def _active(key: str, levels: list[Level], states: dict[str, bool]) -> bool | None:
    """True only when some state says active and none says otherwise; None when unknown."""
    seen = [
        state
        for level in levels
        for listed, state in level.users
        if listed == key and state is not None
    ]
    if key in states:
        seen.append(states[key])
    if any(state is False for state in seen):
        return False
    return True if seen else None


def _note_inexact(
    levels: list[Level], given: Checked, sound: set[str], reasons: Counter[str]
) -> None:
    for level in levels:
        reasons[USER_KEY_MISSING] += sum(1 for key, _ in level.users if not key)
        reasons[ENTRY_UNKNOWN] += level.unknown_entries
        reasons[LISTING_INCOMPLETE] += 0 if level.complete else 1
    listed = {group for level in levels for group in level.groups} - sound
    reasons[MEMBERSHIP_UNKNOWN] += sum(1 for group in listed if group not in given.memberships)
    reasons[LISTING_INCOMPLETE] += sum(
        1 for group in listed if group in given.memberships and not given.memberships[group][1]
    )


def _principals(given: Checked, levels: list[Level], reasons: Counter[str]) -> set[Principal]:
    sound = set.intersection(*(set(level.groups) for level in levels))
    _note_inexact(levels, given, sound, reasons)
    emitted: set[Principal] = set()
    covered: set[str] = set()
    for group in sorted(sound):
        principal = group_principal(given.instance, group)
        if principal is None:
            reasons[ID_UNREPRESENTABLE] += 1
            continue
        emitted.add(principal)
        covered |= given.memberships.get(group, (frozenset(), True))[0]
    candidates = {key for level in levels for key, _ in level.users if key}
    candidates |= {key for members, _ in given.memberships.values() for key in members if key}
    for key in sorted(candidates - covered):
        if not all(_qualifies(key, level, given.memberships) for level in levels):
            continue
        state = _active(key, levels, given.states)
        if state is not True:
            reasons[USER_STATE_UNKNOWN] += 1 if state is None else 0
            continue
        principal = user_principal(given.instance, key)
        if principal is None:
            reasons[ID_UNREPRESENTABLE] += 1
            continue
        emitted.add(principal)
    return emitted


def map_access(value: AccessInput) -> AccessResult:
    """The permission evidence of one Confluence item (see the module docstring)."""
    given = checked(value)
    _statuses(given)
    chain = (*given.ancestors, *(n for n in (given.container, given.content) if n is not None))
    restrictions = _restriction_levels(chain)
    space = _space_level(given.space_level)
    reasons: Counter[str] = Counter()
    principals: set[Principal]
    anonymous = given.space_anonymous and not restrictions
    if anonymous and given.site_anonymous is True:
        principals = {Principal(PUBLIC)}
    else:
        if anonymous and given.site_anonymous is None:
            reasons[ANONYMOUS_UNKNOWN] += 1
        principals = _principals(given, [space, *restrictions], reasons)
    if len(principals) > MAX_PRINCIPALS:
        raise unknown("a Confluence item has more than 10,000 principals")
    counts = tuple(sorted((reason, count) for reason, count in reasons.items() if count))
    evidence = PermissionEvidence(frozenset(principals), given.read_at)
    return AccessResult(evidence=evidence, exact=not counts, reasons=counts)
