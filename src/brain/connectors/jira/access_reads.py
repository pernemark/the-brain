"""``permissions()`` for Jira (M06-6 decision 11): read, build one ``AccessRequest``, map it.

Reads, each with the clock read before it, in this order:

1. the item's issue (kinds issue and comment): ``project``, ``archived``, ``reporter``,
   ``assignee`` and ``security``. A comment's issue is the one its path names; the comment is then
   read through that issue's own comment resource, so a comment of another issue answers 404
   (``ItemGone``) and never takes this issue's evidence;
2. the project (by the issue's project id), which must be a configured project, and its
   permission scheme's ``BROWSE_PROJECTS`` grants;
3. the custom fields those grants name (a second read of the issue, ``fields`` exactly those);
4. the security scheme's level ids and the level's grants through ``PermissionReads``, only when
   the issue has a level; the comment and its visibility; the roles list when the visibility
   names a role;
5. the actors of every role a grant or the visibility names (at most 100, else unknown; a 404
   leaves the role unread, ``role_unknown``);
6. memberships of the groups the mapping finds unsound, user states and username lookups
   (:mod:`user_reads`), and the site through ``PermissionReads``.

``ItemGone`` and ``ItemDenied`` come only from the read of the item itself; every other failure is
``PermissionUnknown`` (the client). :func:`build_request` is the connector's only builder of an
``AccessRequest``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from brain.connectors.jira.access_model import (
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
    Site,
    UserLookup,
    UserState,
)
from brain.connectors.jira.access_policy import AccessResult, map_access, needed
from brain.connectors.jira.client import Client
from brain.connectors.jira.config import JiraConfig
from brain.connectors.jira.items_policy import numeric_id, parse_ref
from brain.connectors.jira.payload_policy import (
    parse_browse_grants,
    parse_comment_visibility,
    parse_role_actors,
    with_users,
)
from brain.connectors.jira.reads_policy import (
    BASE_FIELDS,
    ProjectRead,
    field_kinds,
    issue_ids,
    issue_read,
    level_ids,
    project_read,
    role_ids,
    role_refs,
    user_names,
)
from brain.connectors.jira.user_reads import memberships, users
from brain.connectors.jira.value_check import unknown
from brain.core.connector_api import Source

Clock = Callable[[], datetime]
EXPAND = "permissions,user,group,projectRole,field,all"
MAX_ROLES = 100
BUDGET = 3_500


class PermissionReads(Protocol):
    """The reads that have no documented resource (decision 2, the owner question).

    A read that meets a rate limit of the source raises the contract's ``RateLimited``, which
    leaves ``permissions()`` unchanged, never ``PermissionUnknown`` (``docs/work/M06-10.md`` 3)."""

    def level_grants(
        self, source: Source, project_id: str, level_id: str
    ) -> Awaitable[SecurityLevel]: ...

    def site(self, source: Source) -> Awaitable[Site]: ...


@dataclass(repr=False)
class Parts:
    """What one call has read so far; it outlives nothing but the call."""

    kind: str
    project: ProjectRead
    browse: tuple[Holder, ...]
    browse_at: datetime
    site: Site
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
    lookups: Sequence[UserLookup] = (),
) -> AccessRequest:
    """The one ``AccessRequest`` of a call: lookups pass through ``with_users`` and as states."""
    known = {state.key for state in states}
    extra = []
    for lookup in lookups:
        if lookup.key is not None and lookup.active is not None and lookup.key not in known:
            known.add(lookup.key)
            extra.append(UserState(lookup.key, lookup.active, lookup.read_at))
    browse = Grants(with_users(parts.browse, lookups), True, parts.browse_at)
    level = parts.level
    if level is not None:
        given = level.grants
        grants = Grants(with_users(tuple(given.holders), lookups), given.complete, given.read_at)
        level = SecurityLevel(level.id, grants)
    read = parts.project
    project = Project(
        read.id,
        read.type,
        read.archived,
        read.lead,
        browse,
        parts.levels,
        parts.role_names,
        read.read_at,
    )
    roles = tuple(
        RoleActors(r.project_id, with_users(r.actors, lookups), r.read_at) for r in parts.roles
    )
    return AccessRequest(
        instance,
        parts.kind,
        project,
        parts.site,
        parts.issue,
        parts.comment,
        level,
        roles,
        tuple(listings),
        (*states, *extra),
    )


async def _issue(client: Client, ident: str, item: bool, clock: Clock) -> tuple[object, datetime]:
    at = clock()
    return await client.get(("issue", ident), (("fields", ",".join(BASE_FIELDS)),), item=item), at


async def _project(
    client: Client, config: JiraConfig, project_id: str, item: bool, clock: Clock
) -> tuple[ProjectRead, tuple[Holder, ...], datetime]:
    at = clock()
    body = await client.get(("project", project_id), item=item)
    project = project_read(body, project_id, config.projects, at)
    browse_at = clock()
    scheme = await client.get(("project", project_id, "permissionscheme"), (("expand", EXPAND),))
    return project, parse_browse_grants(scheme), browse_at


async def _level(client: Client, parts: Parts, reads: PermissionReads, source: Source) -> None:
    issue = parts.issue
    if issue is None or issue.security is None or issue.security is NO_SECURITY:
        return
    level_id = str(issue.security)
    scheme = await client.get(("project", parts.project.id, "issuesecuritylevelscheme"))
    parts.levels = level_ids(scheme)
    if level_id in parts.levels:
        parts.level = await reads.level_grants(source, parts.project.id, level_id)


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
    parts.role_names = role_refs(await client.get(("role",)))
    found = [role.id for role in parts.role_names if role.name == visibility.role_name]
    return set(found) if len(found) == 1 else set()


async def _roles(client: Client, parts: Parts, wanted: set[str], clock: Clock) -> None:
    if len(wanted) > MAX_ROLES:
        raise unknown("more than 100 Jira roles are named")
    for role_id in sorted(wanted):
        if numeric_id(role_id) is None:
            continue  # never requested: the role stays unread (role_unknown)
        at = clock()
        body = await client.get(("project", parts.project.id, "role", role_id), missing=True)
        if body is None:
            continue
        actors = parse_role_actors(body)
        if actors.role_id != role_id:
            raise unknown("a Jira role read is not the role asked")
        parts.roles.append(RoleActors(parts.project.id, actors, at))


def _holders(parts: Parts) -> tuple[Holder, ...]:
    level = () if parts.level is None else tuple(parts.level.grants.holders)
    return (*parts.browse, *level)


async def _parts(
    client: Client,
    config: JiraConfig,
    reads: PermissionReads,
    source: Source,
    ref: tuple[str, str, str | None],
    clock: Clock,
) -> tuple[Parts, set[str]]:
    kind, ident, issue_key = ref
    issue_body: object = None
    issue_at = clock()
    if kind == "project":
        project_id = ident
    else:
        target = ident if kind == "issue" else issue_key
        assert target is not None
        issue_body, issue_at = await _issue(client, target, kind == "issue", clock)
        found, project_id = issue_ids(issue_body)
        if kind == "issue" and found != ident:
            raise unknown("the Jira issue read is not the issue asked")
    project, browse, browse_at = await _project(
        client, config, project_id, kind == "project", clock
    )
    parts = Parts(kind, project, browse, browse_at, await reads.site(source))
    if kind != "project":
        kinds = field_kinds(browse)
        extra = None
        if kinds:
            query = (("fields", ",".join(sorted(kinds))),)
            extra = await client.get(("issue", issue_ids(issue_body)[0]), query)
        parts.issue = issue_read(issue_body, extra, kinds, issue_at)
        await _level(client, parts, reads, source)
    wanted = role_ids(_holders(parts))
    if kind == "comment":
        wanted |= await _comment(client, parts, ident, clock)
    return parts, wanted


async def permissions(
    client: Client,
    config: JiraConfig,
    reads: PermissionReads,
    source: Source,
    external_id: str,
    path: str | None,
    clock: Clock,
) -> AccessResult:
    ref = parse_ref(external_id, path)
    if ref is None:
        raise unknown("the Jira item reference is not one of this connector's")
    parts, wanted = await _parts(client, config, reads, source, ref, clock)
    await _roles(client, parts, wanted, clock)
    first = needed(build_request(config.instance, parts))
    listings = await memberships(client, first.groups, clock)
    keys = {*first.users, *(key for listing in listings for key in listing.members)}
    states, lookups = await users(client, sorted(keys), sorted(user_names(_holders(parts))), clock)
    return map_access(build_request(config.instance, parts, listings, states, lookups))
