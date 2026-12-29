"""``permissions()`` for Jira Cloud (M06-12 decision 8): read, build one ``AccessRequest``, map it.

Reads, each with the clock read before it, in this order:

1. the item's issue (kinds issue and comment): ``project``, ``reporter``, ``assignee`` and
   ``security``. A comment's issue is the one its path names; the comment is then read through that
   issue's own comment resource, so a comment of another issue answers 404 (``ItemGone``);
2. the project (by the issue's project id), which must be a configured project, and its
   permission scheme's ``BROWSE_PROJECTS`` grants;
3. the custom fields those grants name (a second read of the issue, ``fields`` exactly those);
4. only when the issue has a level: the project's security scheme and the level's members;
5. the comment and its visibility; the project's roles when the visibility names a role;
6. the actors of every role a grant or the visibility names (at most 100, else unknown);
7. memberships of the groups the mapping finds unsound and account states
   (:mod:`listing_reads`).

``ItemGone`` and ``ItemDenied`` come only from the read of the item itself; every other failure is
``PermissionUnknown`` (the client). Nothing is kept between two calls.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from brain.connectors.jiracloud.access_model import (
    NO_SECURITY,
    AccessRequest,
    Comment,
    Grants,
    Holder,
    Issue,
    Membership,
    Project,
    RoleActors,
    RoleRef,
    RoleVisibility,
    SecurityLevel,
    UserState,
)
from brain.connectors.jiracloud.access_policy import AccessResult, map_access, needed
from brain.connectors.jiracloud.client import Client
from brain.connectors.jiracloud.config import JiraCloudConfig
from brain.connectors.jiracloud.items_policy import numeric_id, parse_ref
from brain.connectors.jiracloud.listing_reads import level_members, memberships, users
from brain.connectors.jiracloud.payload_policy import (
    parse_browse_grants,
    parse_comment_visibility,
    parse_role_actors,
)
from brain.connectors.jiracloud.reads_policy import (
    BASE_FIELDS,
    ProjectRead,
    field_kinds,
    issue_ids,
    issue_read,
    level_scheme,
    project_read,
    role_ids,
    role_refs,
)
from brain.connectors.jiracloud.value_check import unknown

Clock = Callable[[], datetime]
EXPAND = "permissions,user,group,projectRole,field,all"
MAX_ROLES = 100
BUDGET = 3_700


@dataclass(repr=False)
class Parts:
    """What one call has read so far; it outlives nothing but the call."""

    kind: str
    project: ProjectRead
    browse: tuple[Holder, ...]
    browse_at: datetime
    issue: Issue | None = None
    comment: Comment | None = None
    levels: tuple[str, ...] | None = None
    level: SecurityLevel | None = None
    role_names: tuple[RoleRef, ...] | None = None
    roles: list[RoleActors] = field(default_factory=list)

    def __repr__(self) -> str:
        return f"<Parts {self.kind}>"


def build_request(
    instance: str,
    parts: Parts,
    listings: Sequence[Membership] = (),
    states: Sequence[UserState] = (),
) -> AccessRequest:
    """The one ``AccessRequest`` of a call."""
    read = parts.project
    project = Project(
        read.id,
        read.type,
        read.style,
        read.archived,
        read.lead,
        Grants(parts.browse, True, parts.browse_at),
        parts.levels,
        parts.role_names,
        read.read_at,
    )
    return AccessRequest(
        instance,
        parts.kind,
        project,
        parts.issue,
        parts.comment,
        parts.level,
        tuple(parts.roles),
        tuple(listings),
        tuple(states),
    )


async def _project(
    client: Client, config: JiraCloudConfig, project_id: str, item: bool, clock: Clock
) -> Parts:
    at = clock()
    body = await client.get(("project", project_id), item=item)
    project = project_read(body, project_id, config.projects, at)
    browse_at = clock()
    scheme = await client.get(("project", project_id, "permissionscheme"), (("expand", EXPAND),))
    return Parts("project", project, parse_browse_grants(scheme), browse_at)


async def _level(client: Client, parts: Parts, clock: Clock) -> None:
    issue = parts.issue
    if issue is None or issue.security is None or issue.security is NO_SECURITY:
        return
    level_id = str(issue.security)
    body = await client.get(("project", parts.project.id, "issuesecuritylevelscheme"))
    scheme, parts.levels = level_scheme(body)
    if level_id in parts.levels:
        parts.level = await level_members(client, scheme, level_id, clock)


async def _comment(client: Client, parts: Parts, comment_id: str, clock: Clock) -> set[str]:
    assert parts.issue is not None
    at = clock()
    body = await client.get(("issue", parts.issue.id, "comment", comment_id), item=True)
    if numeric_id(body.get("id") if type(body) is dict else None) != comment_id:
        raise unknown("the Jira comment read is not the comment asked")
    visibility = parse_comment_visibility(body)
    parts.comment = Comment(comment_id, parts.issue.id, visibility, at)
    if type(visibility) is not RoleVisibility:
        return set()
    listed = await client.get(("project", parts.project.id, "roledetails"))
    parts.role_names = role_refs(listed)
    found = [role.id for role in parts.role_names if role.name == visibility.role_name]
    return set(found) if len(found) == 1 else set()


async def _roles(client: Client, parts: Parts, wanted: set[str], clock: Clock) -> None:
    if len(wanted) > MAX_ROLES:
        raise unknown("more than 100 Jira roles are named")
    for role_id in sorted(wanted):
        if numeric_id(role_id) is None:
            continue  # never requested: the role stays unread (role_unknown)
        at = clock()
        body = await client.get(("project", parts.project.id, "role", role_id))
        actors = parse_role_actors(body)
        if actors.role_id != role_id:
            raise unknown("a Jira role read is not the role asked")
        parts.roles.append(RoleActors(parts.project.id, actors, at))


async def _parts(
    client: Client, config: JiraCloudConfig, ref: tuple[str, str, str | None], clock: Clock
) -> tuple[Parts, set[str]]:
    kind, ident, issue_key = ref
    if kind == "project":
        parts = await _project(client, config, ident, True, clock)
        return parts, role_ids(parts.browse)
    target = ident if kind == "issue" else issue_key
    assert target is not None
    issue_at = clock()
    fields = (("fields", ",".join(BASE_FIELDS)),)
    body = await client.get(("issue", target), fields, item=kind == "issue")
    found, project_id = issue_ids(body)
    if kind == "issue" and found != ident:
        raise unknown("the Jira issue read is not the issue asked")
    parts = await _project(client, config, project_id, False, clock)
    parts.kind = kind
    kinds = field_kinds(parts.browse)
    extra = None
    if kinds:
        query = (("fields", ",".join(sorted(kinds))),)
        extra = await client.get(("issue", found), query)
    parts.issue = issue_read(body, extra, kinds, issue_at)
    await _level(client, parts, clock)
    level = () if parts.level is None else tuple(parts.level.grants.holders)
    wanted = role_ids((*parts.browse, *level))
    if kind == "comment":
        wanted |= await _comment(client, parts, ident, clock)
    return parts, wanted


async def permissions(
    client: Client, config: JiraCloudConfig, external_id: str, path: str | None, clock: Clock
) -> AccessResult:
    ref = parse_ref(external_id, path)
    if ref is None:
        raise unknown("the Jira item reference is not one of this connector's")
    parts, wanted = await _parts(client, config, ref, clock)
    await _roles(client, parts, wanted, clock)
    first = needed(build_request(config.instance, parts))
    listings, states = await memberships(client, first.groups, clock)
    accounts = {*first.users, *(a for listing in listings for a in listing.members)}
    states.update(
        (state.account_id, state)
        for state in await users(client, sorted(accounts - set(states)), clock)
    )
    ordered = [states[account] for account in sorted(states)]
    return map_access(build_request(config.instance, parts, listings, ordered))
