"""The Jira Data Center permission mapping (M06-5, spec D1, D5, D13). Pure: no I/O.

Who may read an item is the intersection of levels (decision 1): the browse level (holders of
``BROWSE_PROJECTS`` in the project's permission scheme), the issue's security level when it has
one (issue and comment), and a comment's visibility level when it has one. Within a level, holders
are a union (:mod:`brain.connectors.jira.holder_policy`); Jira has no deny entry.

Evidence is a union of principals, so only **sound** principals are emitted, whose every holder
satisfies every level (decision 4): ``public`` when every level holds ``anyone`` and the site
anonymous setting is known to be on (then the evidence is exactly ``{public}``); else
``jira:authenticated/<i>`` when every level holds ``anyone`` or ``authenticated`` (then exactly that
one); else each application key, group and user that satisfies every level, users that are listed
members of an emitted group left out. A user satisfies a level directly or through a group whose
membership listing lists it, and is emitted only when known to be active.

Fail closed (decision 2): leaving out a principal only narrows, and marks the result inexact with a
fixed reason. A level is never left out: a level whose holders all drop stays, and nobody satisfies
it. What decides whether a level exists is never dropped: unknown browse grants, an unknown
security state or level, an unknown visibility, an unmapped project or issue (decision 10), and
more than 10,000 principals raise :class:`PermissionUnknown` with fixed text.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from brain.connectors.jira.access_check import Checked, checked
from brain.connectors.jira.access_model import (
    AccessRequest,
    GroupVisibility,
    NoSecurity,
    NoVisibility,
    RoleVisibility,
)
from brain.connectors.jira.access_walk import Listing, People
from brain.connectors.jira.holder_policy import (
    ANONYMOUS_UNKNOWN,
    ID_UNREPRESENTABLE,
    LISTING_INCOMPLETE,
    MEMBERSHIP_UNKNOWN,
    REASONS,
    ROLE_UNKNOWN,
    ROLE_UNRESOLVED,
    USER_STATE_UNKNOWN,
    Members,
    add_people,
    level_members,
)
from brain.connectors.jira.principal_policy import (
    app_principal,
    authenticated_principal,
    group_principal,
    user_principal,
)
from brain.connectors.jira.value_check import unknown
from brain.core.connector_api import PUBLIC, PermissionEvidence, PermissionUnknown, Principal

MAX_PRINCIPALS = 10_000
MAPPED_PROJECT_TYPES = ("software", "business")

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
        raise unknown("the Jira issue security level holders are not given")
    return _listing(given.level[1], given, reasons)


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
        add_people(members, People((), frozenset({visibility.group})), reasons)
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


def _active(given: Checked, key: str) -> bool | None:
    seen = given.states.get(key, [])
    if False in seen:
        return False
    return True if seen else None


def _user_ok(given: Checked, key: str, level: Members) -> bool:
    if level.anyone or level.authenticated or key in level.users:
        return True
    listings = given.memberships
    return any(group in listings and key in listings[group][0] for group in level.groups)


def _emit(
    built: Principal | None, emitted: set[Principal], reasons: Counter[str]
) -> Principal | None:
    if built is None:
        reasons[ID_UNREPRESENTABLE] += 1
    else:
        emitted.add(built)
    return built


def _sound(levels: list[Members], test: Callable[[Members], bool]) -> bool:
    return all(test(level) for level in levels)


def _app_ok(app: str) -> Callable[[Members], bool]:
    return lambda level: level.anyone or level.authenticated or app in level.apps


def _group_ok(group: str) -> Callable[[Members], bool]:
    return lambda level: level.anyone or level.authenticated or group in level.groups


def _principals(given: Checked, levels: list[Members], reasons: Counter[str]) -> set[Principal]:
    emitted: set[Principal] = set()
    apps = set().union(*(level.apps for level in levels))
    for app in sorted(apps):
        if _sound(levels, _app_ok(app)):
            _emit(app_principal(given.instance, app), emitted, reasons)
        else:
            reasons[MEMBERSHIP_UNKNOWN] += 1  # who holds the application is not read
    covered: set[str] = set()
    for group in sorted(set().union(*(level.groups for level in levels))):
        listing = given.memberships.get(group)
        if _sound(levels, _group_ok(group)):
            if _emit(group_principal(given.instance, group), emitted, reasons) and listing:
                covered |= listing[0]
        elif listing is None:
            reasons[MEMBERSHIP_UNKNOWN] += 1
        elif not listing[1]:
            reasons[LISTING_INCOMPLETE] += 1
    candidates = set().union(*(level.users for level in levels))
    candidates |= set().union(*(members for members, _ in given.memberships.values()))
    for key in sorted(candidates - covered):
        if not all(_user_ok(given, key, level) for level in levels):
            continue
        state = _active(given, key)
        if state is None:
            reasons[USER_STATE_UNKNOWN] += 1
        elif state:
            _emit(user_principal(given.instance, key), emitted, reasons)
    return emitted


def _evidence_principals(
    given: Checked, levels: list[Members], reasons: Counter[str]
) -> set[Principal]:
    everyone = _sound(levels, lambda m: m.anyone)
    if everyone and given.site is True:
        return {Principal(PUBLIC)}
    if _sound(levels, lambda m: m.anyone or m.authenticated):
        if everyone and given.site is None:
            reasons[ANONYMOUS_UNKNOWN] += 1
        emitted: set[Principal] = set()
        _emit(authenticated_principal(given.instance), emitted, reasons)
        return emitted
    return _principals(given, levels, reasons)


def _map(request: AccessRequest) -> AccessResult:
    given = checked(request)
    _mapped(given)
    reasons: Counter[str] = Counter()
    levels = _levels(given, reasons)
    principals = _evidence_principals(given, levels, reasons)
    if len(principals) > MAX_PRINCIPALS:
        raise unknown("a Jira item has more than 10,000 principals")
    counts = tuple(sorted((reason, count) for reason, count in reasons.items() if count))
    evidence = PermissionEvidence(frozenset(principals), given.read_at)
    return AccessResult(evidence=evidence, exact=not counts, reasons=counts)


def _needed(request: AccessRequest) -> Needed:
    given = checked(request)
    _mapped(given)
    levels = _levels(given, Counter())
    if _sound(levels, lambda m: m.anyone or m.authenticated):
        return Needed((), ())
    groups = set().union(*(level.groups for level in levels))
    unsound = sorted(group for group in groups if not _sound(levels, _group_ok(group)))
    users = sorted(set().union(*(level.users for level in levels)))
    return Needed(tuple(unsound), tuple(users))


@dataclass(frozen=True, repr=False)
class Needed:
    """What the mapping of a request would read next: the groups listed at some level but not
    sound (their memberships, M06-5 decision 9) and the user keys named at some level."""

    groups: tuple[str, ...]
    users: tuple[str, ...]

    def __repr__(self) -> str:
        return f"<Needed {len(self.groups)} groups {len(self.users)} users>"


def _guarded[T](run: Callable[[AccessRequest], T], request: AccessRequest) -> T:
    """``run(request)``; any failure is :class:`PermissionUnknown` with fixed text, unchained.

    The replacement is raised outside the ``except`` block, so no exception carrying input text
    is chained to it (M06-6 criterion 14(d)).
    """
    try:
        return run(request)
    except PermissionUnknown as error:
        failure = PermissionUnknown(*error.args)
    except Exception:
        failure = unknown("the Jira permission mapping failed")
    raise failure


def needed(request: AccessRequest) -> Needed:
    """The memberships and user states the mapping of ``request`` can use (M06-6 decision 11)."""
    return _guarded(_needed, request)


def map_access(request: AccessRequest) -> AccessResult:
    """The permission evidence of one Jira project, issue or comment (see the module docstring)."""
    return _guarded(_map, request)
