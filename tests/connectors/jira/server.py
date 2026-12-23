"""A synthetic Jira Data Center site served through ``ReplayTransport`` (M06-6 tests).

Synthetic: every key, name, id, user and body is invented; the host is under ``example.test``
(RFC 2606) with a context path. Shapes follow the public "Jira Server platform REST API
reference" (9.12) and "Jira Software Data Center REST API Reference" (10.0), as
``fixtures/README.md`` says. URLs are built here independently of the connector (every path
segment and query value percent-encoded with nothing safe), so an encoding change in the
connector makes a request no exchange matches.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from brain.connectors.jira.access_model import SecurityLevel, Site
from brain.connectors.jira.access_reads import PermissionReads
from brain.connectors.jira.connector import JiraConnector, Undocumented, factory
from brain.connectors.jira.instance import instance_key
from brain.connectors.jira.principal_policy import (
    authenticated_principal,
    group_principal,
    user_principal,
)
from brain.core.connector_api import (
    CheckedConnector,
    PermissionUnknown,
    Registry,
    Source,
    SourceLimits,
)
from brain.core.fetch_policy import parse_url
from brain.core.secret_refs import SecretReader
from brain.testing.fake_fetch import Exchange, ReplayTransport, replay_fetcher

BASE = "https://jira.example.test/jira"
INSTANCE = instance_key(BASE)
TOKEN = "JIRA-CANARY-0-synthetic-token"
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
MANY = 100_000
ISSUE_FIELDS = (
    "project,archived,summary,issuetype,status,priority,resolution,labels,components,"
    "fixVersions,created,updated,duedate,description,reporter,assignee,issuelinks,parent,subtasks"
)
BASE_FIELDS = "project,archived,reporter,assignee,security"
EXPAND = "permissions,user,group,projectRole,field,all"
JSON = (("Content-Type", "application/json"),)
Json = Any


def auth() -> str:
    found = authenticated_principal(INSTANCE)
    assert found is not None
    return found.value


def group(name: str) -> str:
    found = group_principal(INSTANCE, name)
    assert found is not None
    return found.value


def user(key: str) -> str:
    found = user_principal(INSTANCE, key)
    assert found is not None
    return found.value


def values(evidence: object) -> set[str]:
    return {p.value for p in evidence.principals}  # type: ignore[attr-defined]


def api(*parts: str, query: Iterable[tuple[str, str]] = ()) -> str:
    url = BASE + "/rest/api/2/" + "/".join(quote(part, safe="") for part in parts)
    pairs = [f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in query]
    if pairs:
        url += "?" + "&".join(pairs)
    return parse_url(url).text


def reply(url: str, body: Json, status: int = 200, times: int = MANY) -> Exchange:
    raw = body if type(body) is bytes else json.dumps(body).encode()
    return Exchange("GET", url, status, JSON, raw, (("Accept", "application/json"),), times)


def status(url: str, code: int, times: int = MANY, media: str = "text/html") -> Exchange:
    body = b"<html>JIRA-CANARY-99 error page</html>"
    return Exchange("GET", url, code, (("Content-Type", media),), body, (), times)


def limited(url: str, *headers: tuple[str, str]) -> Exchange:
    """A 429 with ``headers``, its body and one more header holding a canary."""
    canary = ("X-RateLimit-Node", "JIRA-CANARY-98")
    return replace(status(url, 429), headers=(("Content-Type", "text/html"), canary, *headers))


def paged(
    parts: tuple[str, ...],
    query: tuple[tuple[str, str], ...],
    key: str,
    entries: list[Json],
    size: int,
    *,
    extra: Mapping[str, Json] | None = None,
) -> list[Exchange]:
    """Offset pages of ``entries`` (``total`` and, for members, ``isLast``)."""
    found = []
    start = 0
    while True:
        chunk = entries[start : start + size]
        body: dict[str, Json] = {"startAt": start, "maxResults": size, "total": len(entries)}
        body[key] = chunk
        body.update(extra or {})
        asked = (*query, ("startAt", str(start)), ("maxResults", str(size)))
        found.append(reply(api(*parts, query=asked), body))
        start += len(chunk)
        if start >= len(entries):
            return found


def search(jql: str, results: list[Json], size: int = 50) -> list[Exchange]:
    query = (("jql", jql), ("fields", ISSUE_FIELDS))
    shown = [_only(result, ISSUE_FIELDS.split(",")) for result in results]
    return paged(("search",), query, "issues", shown, size)


def _only(issue: Json, fields: list[str]) -> Json:
    given = issue.get("fields", {})
    return {**issue, "fields": {f: given[f] for f in fields if f in given}}


def project(pid: str, key: str, **more: Json) -> Json:
    body = {
        "id": pid,
        "key": key,
        "name": f"{key} JIRA-CANARY-1 project",
        "projectTypeKey": "software",
        "archived": False,
        "lead": {"key": f"lead-{key.lower()}", "name": f"JIRA-CANARY-2-{key}"},
        "self": "https://elsewhere.example.test/JIRA-CANARY-3",
    }
    body.update(more)
    return body


def issue(iid: str, key: str, pid: str, **fields: Json) -> Json:
    base = {
        "project": {"id": pid, "key": key.split("-")[0]},
        "summary": f"JIRA-CANARY-4 summary of {key}",
        "updated": "2026-02-01T10:00:00.000+0000",
        "created": "2026-01-01T10:00:00.000+0000",
        "reporter": {"key": "user-r", "name": "JIRA-CANARY-5", "displayName": "JIRA-CANARY-6"},
        "assignee": None,
        "security": None,
    }
    base.update(fields)
    return {"id": iid, "key": key, "self": "https://elsewhere.example.test/x", "fields": base}


def comment(cid: str, **more: Json) -> Json:
    body = {
        "id": cid,
        "body": f"JIRA-CANARY-7 comment {cid}",
        "author": {"key": "user-c", "name": "JIRA-CANARY-8"},
        "created": "2026-01-02T10:00:00.000+0000",
        "updated": "2026-01-02T10:00:00.000+0000",
    }
    body.update(more)
    return body


def grant(holder: Json, permission: str = "BROWSE_PROJECTS") -> Json:
    return {"id": 1, "holder": holder, "permission": permission}


@dataclass
class FakeSite:
    """One synthetic site: its projects, issues, comments and permission data."""

    projects: list[Json] = field(default_factory=list)
    issues: list[Json] = field(default_factory=list)
    comments: dict[str, list[Json]] = field(default_factory=dict)
    grants: dict[str, list[Json]] = field(default_factory=dict)
    levels: dict[str, list[str]] = field(default_factory=dict)
    roles: dict[tuple[str, str], Json] = field(default_factory=dict)
    role_list: list[Json] = field(default_factory=list)
    groups: dict[str, list[Json]] = field(default_factory=dict)
    users: dict[str, Json] = field(default_factory=dict)
    names: dict[str, Json] = field(default_factory=dict)
    extra: list[Exchange] = field(default_factory=list)

    def exchanges(self) -> list[Exchange]:
        found = list(self.extra)
        for body in self.projects:
            pid, key = str(body["id"]), str(body["key"])
            found += [reply(api("project", key), body), reply(api("project", pid), body)]
            mine = [i for i in self.issues if i["fields"]["project"]["id"] == pid]
            found += search(f"project = {pid} ORDER BY created ASC, key ASC", mine)
            scheme = {"id": 1, "name": "JIRA-CANARY-9", "permissions": self.grants.get(pid, [])}
            found.append(
                reply(api("project", pid, "permissionscheme", query=[("expand", EXPAND)]), scheme)
            )
            levels = {
                "id": 1,
                "levels": [{"id": lv, "name": "x"} for lv in self.levels.get(pid, [])],
            }
            found.append(reply(api("project", pid, "issuesecuritylevelscheme"), levels))
        for body in self.issues:
            found += self._issue(body)
        for (pid, rid), body in self.roles.items():
            url = api("project", pid, "role", rid)
            found.append(status(url, body) if type(body) is int else reply(url, body))
        found.append(reply(api("role"), self.role_list))
        for group, members in self.groups.items():
            query = (("groupname", group), ("includeInactiveUsers", "false"))
            found += paged(
                ("group", "member"), query, "values", members, 50, extra={"isLast": False}
            )
            found[-1].body = _last(found[-1].body)
        for key, body in self.users.items():
            url = api("user", query=[("key", key)])
            found.append(status(url, body) if type(body) is int else reply(url, body))
        for name, body in self.names.items():
            url = api("user", query=[("username", name)])
            found.append(status(url, body) if type(body) is int else reply(url, body))
        return found

    def _issue(self, body: Json) -> list[Exchange]:
        iid, key = str(body["id"]), str(body["key"])
        found = []
        for ident in (iid, key):
            for fields in (ISSUE_FIELDS, BASE_FIELDS):
                shown = _only(body, fields.split(","))
                found.append(reply(api("issue", ident, query=[("fields", fields)]), shown))
        pid = str(body["fields"]["project"]["id"])
        named = {
            g["holder"].get("parameter")
            for g in self.grants.get(pid, [])
            if g["holder"].get("type") in ("userCustomField", "groupCustomField")
        }
        custom = sorted(str(f) for f in named if f)
        if custom:
            url = api("issue", iid, query=[("fields", ",".join(custom))])
            found.append(reply(url, _only(body, custom)))
        listed = self.comments.get(iid, [])
        found += paged(
            ("issue", iid, "comment"), (("orderBy", "created"),), "comments", listed, 100
        )
        for item in listed:
            found.append(reply(api("issue", iid, "comment", str(item["id"])), item))
        return found


def _last(raw: object) -> bytes:
    assert type(raw) is bytes
    body = json.loads(raw)
    body["isLast"] = True
    return json.dumps(body).encode()


def config(*keys: str, base: str = BASE) -> dict[str, object]:
    return {"base_url": base, "token_ref": "jira_token", "projects": [{"key": k} for k in keys]}


def source(
    transport: ReplayTransport,
    *keys: str,
    base: str = BASE,
    limit: int | None = None,
    raw: Mapping[str, object] | None = None,
    allow: Iterable[Mapping[str, Any]] = (),
) -> Source:
    sid = uuid.uuid4()
    fetcher = replay_fetcher(transport, source_id=sid, allow=allow)
    limits = SourceLimits() if limit is None else SourceLimits(max_item_bytes=limit)
    settings = dict(raw) if raw is not None else config(*keys, base=base)
    return Source(sid, "jira", settings, SecretReader(lambda _: TOKEN), limits, fetcher)


@dataclass
class Reads:
    """A synthetic ``PermissionReads``: level grants by (project, level), and the site."""

    levels: dict[tuple[str, str], SecurityLevel] = field(default_factory=dict)
    anonymous: bool | None = None
    site_at: datetime = NOW
    calls: list[str] = field(default_factory=list)

    async def level_grants(self, source: Source, project_id: str, level_id: str) -> SecurityLevel:
        self.calls.append("level")
        found = self.levels.get((project_id, level_id))
        if found is None:
            raise PermissionUnknown("no synthetic level")
        return found

    async def site(self, source: Source) -> Site:
        self.calls.append("site")
        return Site(self.anonymous, self.site_at)


async def no_sleep(seconds: float) -> None:
    raise AssertionError("the connector slept in a test that expects no wait")


def connector(
    reads: PermissionReads | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Awaitable[None]] = no_sleep,
) -> CheckedConnector:
    """The checked connector with a fixed clock; without ``reads``, the factory's reads."""
    registry = Registry()
    ticks = clock or (lambda: NOW)
    given: PermissionReads = Undocumented(ticks) if reads is None else reads
    registry.register("jira", lambda: JiraConnector(given, ticks, sleep))
    return registry.get("jira")()


def factory_connector() -> CheckedConnector:
    registry = Registry()
    registry.register("jira", factory)
    return registry.get("jira")()


def serve(site: FakeSite, *extra: Exchange) -> ReplayTransport:
    return ReplayTransport([*extra, *site.exchanges()])


def discover_jql(pid: str) -> str:
    return f"project = {pid} ORDER BY created ASC, key ASC"


def search_page(
    jql: str,
    start: int,
    results: list[Json],
    total: int | str | None = None,
    size: int = 50,
    times: int = MANY,
    **extra: Json,
) -> Exchange:
    """One search page asked at ``start`` (``total`` defaults to ``start`` + the count)."""
    body: dict[str, Json] = {"startAt": start, "maxResults": size}
    body["total"] = start + len(results) if total is None else total
    body["issues"] = [_only(r, ISSUE_FIELDS.split(",")) for r in results]
    body.update(extra)
    if body["total"] == "absent":
        del body["total"]
    query = [("jql", jql), ("fields", ISSUE_FIELDS), ("startAt", str(start))]
    return reply(api("search", query=[*query, ("maxResults", str(size))]), body, times=times)


def comment_page(
    iid: str, start: int, entries: list[Json], total: int | None = None, times: int = MANY
) -> Exchange:
    body = {"startAt": start, "maxResults": 100, "comments": entries}
    body["total"] = start + len(entries) if total is None else total
    query = [("orderBy", "created"), ("startAt", str(start)), ("maxResults", "100")]
    return reply(api("issue", iid, "comment", query=query), body, times=times)


class IndexedTransport(ReplayTransport):
    """``ReplayTransport`` that looks exchanges up by URL first, for servers of many thousand
    exchanges; matching, recording and the checks are ``ReplayTransport``'s own."""

    def __init__(self, exchanges: list[Exchange]) -> None:
        super().__init__(exchanges)
        self.index: dict[str, list[Exchange]] = {}
        for exchange in exchanges:
            self.index.setdefault(exchange.url, []).append(exchange)

    async def send(self, hop: Any) -> Any:
        everything = self.exchanges
        self.exchanges = self.index.get(hop.url.text, [])
        try:
            return await super().send(hop)
        finally:
            self.exchanges = everything
