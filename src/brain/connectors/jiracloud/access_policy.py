"""The Jira Cloud permission mapping (M06-11, spec D1, D5, D13). Pure: no I/O.

Who may read an item is the intersection of levels: the browse level (holders of
``BROWSE_PROJECTS`` in the project's permission scheme), the issue's security level when it has
one (issue and comment), and a comment's visibility level when it has one. Within a level, holders
are a union (:mod:`brain.connectors.jiracloud.holder_policy`).

Evidence is a union of principals, so only **sound** principals are emitted, whose every holder
satisfies every level: ``jiracloud:authenticated/<i>`` when every level holds ``anyone`` or
``authenticated`` (then exactly that one); else each application key, group and account that
satisfies every level, accounts that are listed members of an emitted group left out. An account
satisfies a level directly or through a group whose membership listing lists it, and is emitted
only when known to be active with ``accountType`` ``atlassian``. ``public`` is never emitted.

Fail closed: leaving out a principal only narrows, and marks the result inexact with a fixed
reason. A level is never left out: a level whose holders all drop stays, and nobody satisfies it.
What decides whether a level exists is never dropped: unknown browse grants, an unknown security
state or level, a member list of a level that was not read to its end, an unknown visibility, a
project that is not a company-managed software or business project, an archived item, and more
than 10,000 principals raise :class:`PermissionUnknown` with fixed text.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from brain.connectors.jiracloud.access_check import Checked, checked
from brain.connectors.jiracloud.access_model import (
    AccessRequest,
    GroupVisibility,
    NoSecurity,
    NoVisibility,
    RoleVisibility,
)
from brain.connectors.jiracloud.access_walk import Listing
from brain.connectors.jiracloud.holder_policy import (
    GROUP_UNRESOLVED,
    LISTING_INCOMPLETE,
    REASONS,
    ROLE_UNKNOWN,
    ROLE_UNRESOLVED,
    Members,
    add_people,
    level_members,
)
from brain.connectors.jiracloud.soundness_policy import group_ok, sound, sound_principals
from brain.connectors.jiracloud.value_check import unknown, usable
from brain.core.connector_api import PermissionEvidence, PermissionUnknown

MAX_PRINCIPALS = 10_000
MAPPED_PROJECT_TYPES = ("software", "business")
# Company-managed. A team-managed project ("next-gen") has access levels nobody documents.
MAPPED_PROJECT_STYLE = "classic"
__all__ = ["MAX_PRINCIPALS", "REASONS", "AccessResult", "Needed", "map_access", "needed"]


@dataclass(frozen=True, repr=False)
class AccessResult:
    """The evidence, whether it is exact, and the inexact reasons with their counts."""

    evidence: PermissionEvidence
    exact: bool
    reasons: tuple[tuple[str, int], ...] = field(default=())

    def __repr__(self) -> str:
        return f"<AccessResult {len(self.evidence.principals)} principals exact={self.exact}>"


def _mapped(given: Checked) -> None:
    if given.project_style != MAPPED_PROJECT_STYLE:
        raise unknown("the Jira project style is not mapped")
    if given.project_type not in MAPPED_PROJECT_TYPES:
        raise unknown("the Jira project type is not mapped")
    if given.project_archived:
        raise unknown("the Jira project is archived")
    if given.kind != "project" and given.issue_project_id != given.project_id:
        raise unknown("the Jira issue belongs to another project")
    if given.kind != "project" and given.issue_archived:
        raise unknown("the Jira issue is archived")
    if given.kind == "comment" and given.comment_issue_id != given.issue_id:
        raise unknown("the Jira comment belongs to another issue")


def _listing(listing: Listing, given: Checked, reasons: Counter[str]) -> Members:
    if not listing.complete:
        if not listing.holders:
            raise unknown("a Jira holder listing is incomplete and empty")
        reasons[LISTING_INCOMPLETE] += 1
    return level_members(listing.holders, given, reasons)


def _security_level(given: Checked, reasons: Counter[str]) -> Members | None:
    security = given.security
    if security is None:
        raise unknown("the Jira issue security state is unknown")
    if type(security) is NoSecurity:
        return None
    if given.security_levels is None or security not in given.security_levels:
        raise unknown("the Jira issue security level is not known in its project")
    if given.level is None or given.level[0] != security:
        raise unknown("the Jira issue security level members are not given")
    if not given.level[1].complete:
        raise unknown("the Jira issue security level members were not read to their end")
    return level_members(given.level[1].holders, given, reasons)


def _role(given: Checked, role_id: str | None, name: str | None, reasons: Counter[str]) -> Members:
    members = Members()
    if role_id is None:
        found = [ident for ident, title in given.role_names or () if title == name]
        if given.role_names is None or len(found) != 1:
            reasons[ROLE_UNRESOLVED] += 1
            return members  # the level stays, with nobody in it
        role_id = found[0]
    if role_id not in given.roles:
        reasons[ROLE_UNKNOWN] += 1
        return members
    add_people(members, given.roles[role_id], reasons)
    return members


def _visibility_level(given: Checked, reasons: Counter[str]) -> Members | None:
    visibility = given.visibility
    if visibility is None:
        raise unknown("the Jira comment visibility is unknown")
    if type(visibility) is NoVisibility:
        return None
    if type(visibility) is GroupVisibility:
        members = Members()
        if visibility.group_id is None or not usable(visibility.group_id):
            reasons[GROUP_UNRESOLVED] += 1  # the level stays, with nobody in it
        else:
            members.groups.add(visibility.group_id)
        return members
    if type(visibility) is not RoleVisibility:
        raise unknown("the Jira comment visibility has an unknown type")
    return _role(given, visibility.role_id, visibility.role_name, reasons)


def _levels(given: Checked, reasons: Counter[str]) -> list[Members]:
    if given.browse is None:
        raise unknown("the Jira browse grants are unknown")
    levels = [_listing(given.browse, given, reasons)]
    if given.kind != "project":
        security = _security_level(given, reasons)
        if security is not None:
            levels.append(security)
    if given.kind == "comment":
        visibility = _visibility_level(given, reasons)
        if visibility is not None:
            levels.append(visibility)
    return levels


def _map(request: AccessRequest) -> AccessResult:
    given = checked(request)
    _mapped(given)
    reasons: Counter[str] = Counter()
    levels = _levels(given, reasons)
    principals = sound_principals(given, levels, reasons)
    if len(principals) > MAX_PRINCIPALS:
        raise unknown("a Jira item has more than 10,000 principals")
    counts = tuple(sorted((reason, count) for reason, count in reasons.items() if count))
    evidence = PermissionEvidence(frozenset(principals), given.read_at)
    return AccessResult(evidence=evidence, exact=not counts, reasons=counts)


def _needed(request: AccessRequest) -> Needed:
    given = checked(request)
    _mapped(given)
    levels = _levels(given, Counter())
    if sound(levels, lambda m: m.everyone):
        return Needed((), ())
    groups = set().union(*(level.groups for level in levels))
    unsound = sorted(group for group in groups if not sound(levels, group_ok(group)))
    users = sorted(set().union(*(level.users for level in levels)))
    return Needed(tuple(unsound), tuple(users))


@dataclass(frozen=True, repr=False)
class Needed:
    """What the mapping of a request would read next: the groups listed at some level but not
    sound (their memberships) and the account ids named at some level."""

    groups: tuple[str, ...]
    users: tuple[str, ...]

    def __repr__(self) -> str:
        return f"<Needed {len(self.groups)} groups {len(self.users)} users>"


def _guarded[T](run: Callable[[AccessRequest], T], request: AccessRequest) -> T:
    """``run(request)``; any failure is :class:`PermissionUnknown` with fixed text, unchained.

    The replacement is raised outside the ``except`` block, so no exception carrying input text
    is chained to it (M06-5 criterion 14).
    """
    try:
        return run(request)
    except PermissionUnknown as error:
        failure = PermissionUnknown(*error.args)
    except Exception:
        failure = unknown("the Jira permission mapping failed")
    raise failure


def needed(request: AccessRequest) -> Needed:
    """The memberships and account states the mapping of ``request`` can use."""
    return _guarded(_needed, request)


def map_access(request: AccessRequest) -> AccessResult:
    """The permission evidence of one Jira project, issue or comment (see the module docstring)."""
    return _guarded(_map, request)
