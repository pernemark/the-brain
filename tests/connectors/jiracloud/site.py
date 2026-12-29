"""A synthetic Jira Cloud site behind ``ReplayTransport`` (M06-12 tests).

Synthetic: every key, name, id, account and body is invented; hosts are under ``.test``
(RFC 6761). Shapes follow the public "Jira Cloud platform REST API" (version 2) documentation. No
real site, company or person appears. The site is stateful: it answers what it holds at the moment
of the request, parsing the URL the connector built.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from brain.connectors.jiracloud.connector import JiraCloudConnector
from brain.connectors.jiracloud.instance import instance_key
from brain.connectors.jiracloud.principal_policy import (
    app_principal,
    authenticated_principal,
    group_principal,
    user_principal,
)
from brain.core.connector_api import CheckedConnector, Registry, Source, SourceLimits
from brain.core.fetch_adapters import Hop
from brain.core.secret_refs import SecretReader
from brain.testing.fake_fetch import (
    FAKE_PUBLIC_ADDRESS,
    Exchange,
    Replayed,
    ReplayTransport,
    replay_fetcher,
)

HOST = "jira-cloud.example.test"
BASE = f"https://{HOST}"
GATEWAY_HOST = "api.example.test"
GATEWAY = f"https://{GATEWAY_HOST}/ex/jira/site-1"
INSTANCE = instance_key(BASE)
TOKEN = "CLOUD-CANARY-TOKEN-synthetic"
ACCOUNT = "cloud-canary-account@example.test"
BOT = "100000:bot"
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ANSWERS = {HOST: (FAKE_PUBLIC_ADDRESS,), GATEWAY_HOST: (FAKE_PUBLIC_ADDRESS,)}
Json = Any


def G(group: str) -> str:
    found = group_principal(INSTANCE, group)
    assert found is not None
    return found.value


def U(account: str) -> str:
    found = user_principal(INSTANCE, account)
    assert found is not None
    return found.value


def A(app: str) -> str:
    found = app_principal(INSTANCE, app)
    assert found is not None
    return found.value


def AUTH() -> str:
    found = authenticated_principal(INSTANCE)
    assert found is not None
    return found.value


def values(evidence: object) -> set[str]:
    return {p.value for p in evidence.principals}  # type: ignore[attr-defined]


def group_holder(group: str) -> Json:
    return {"type": "group", "parameter": "CLOUD-CANARY-name", "value": group}


def user_holder(account: str) -> Json:
    return {"type": "user", "value": account, "user": {"accountId": account}}


def role_holder(role: str) -> Json:
    return {"type": "projectRole", "value": role}


@dataclass
class Comment:
    body: str = "CLOUD-CANARY-comment"
    visibility: Json = None
    author: str = "100000:author"
    updated: str = "2026-01-02T10:00:00.000+0000"


@dataclass
class Issue:
    key: str
    pid: str
    level: str | None = None
    updated: str = "2026-02-01T10:00:00.000+0000"
    summary: str = "CLOUD-CANARY-summary"
    description: str = "CLOUD-CANARY-description"
    fields: dict[str, Json] = field(default_factory=dict)
    absent: set[str] = field(default_factory=set)  # fields no answer holds
    comments: dict[str, Comment] = field(default_factory=dict)


@dataclass
class Space:
    key: str
    grants: list[Json] = field(default_factory=list)
    levels: dict[str, list[Json]] = field(default_factory=dict)
    roles: dict[str, list[Json]] = field(default_factory=dict)
    lead: str = "100000:lead"
    more: dict[str, Json] = field(default_factory=dict)


@dataclass
class Site:
    """``page`` is the most issues, comments or members one answer holds. ``expired_after`` is the
    number of requests after which the token is expired and the site answers as to an anonymous
    visitor. ``override`` maps a text of the URL to ``(status, body)`` or ``(status, body,
    headers)``. ``hidden_from_first`` are issue ids only the listing of ids gives."""

    projects: dict[str, Space] = field(default_factory=dict)
    issues: dict[str, Issue] = field(default_factory=dict)
    groups: dict[str, list[str]] = field(default_factory=dict)
    accounts: dict[str, tuple[bool, str]] = field(default_factory=dict)
    role_names: dict[str, str] = field(default_factory=lambda: {"10100": "Developers"})
    api: str = BASE
    base_url: str = BASE
    page: int = 100
    myself: str = BOT
    expired_after: int | None = None
    override: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    hidden_from_first: set[str] = field(default_factory=set)
    throttle: Callable[[int], tuple[tuple[str, str], ...] | None] | None = None
    requests: int = 0
    dated: bool = False  # honour ``updated >=`` of a search (the contract kit needs it)

    # --- what a request is answered with -------------------------------------------------

    def answer(self, url: str) -> tuple[int, Json, tuple[tuple[str, str], ...]]:
        self.requests += 1
        limited = None if self.throttle is None else self.throttle(self.requests)
        if limited is not None:
            return 429, {"errorMessages": ["CLOUD-CANARY-429-body"]}, limited
        for text, found in self.override.items():
            if text in url:
                return found[0], found[1], found[2] if len(found) > 2 else ()
        parts = urlsplit(url)
        path = url.split("?")[0].removeprefix(self.api + "/rest/api/2/")
        assert "://" not in path, f"a request left the API address: {url}"
        names = [unquote(p) for p in path.split("/")]
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        if self.expired_after is not None and self.requests > self.expired_after:
            if names == ["search", "jql"]:
                return 200, {"isLast": True, "issues": []}, ()
            return (401 if names == ["myself"] else 404), {}, ()
        status, body = self._route(names, query)
        return status, body, ()

    def _route(self, names: list[str], query: dict[str, str]) -> tuple[int, Json]:
        match names:
            case ["serverInfo"]:
                return 200, {"baseUrl": self.base_url, "serverTitle": "CLOUD-CANARY-title"}
            case ["myself"]:
                return 200, {"accountId": self.myself, "emailAddress": ACCOUNT}
            case ["search", "jql"]:
                return self._search(query)
            case ["project", ident]:
                return self._project(ident)
            case ["project", ident, "permissionscheme"]:
                space = self.projects.get(ident)
                if space is None:
                    return 404, {}
                grants = [{"holder": h, "permission": "BROWSE_PROJECTS"} for h in space.grants]
                return 200, {"id": 1, "permissions": grants}
            case ["project", ident, "issuesecuritylevelscheme"]:
                space = self.projects.get(ident)
                if space is None or not space.levels:
                    return 404, {}
                return 200, {"id": 7, "levels": [{"id": lv} for lv in space.levels]}
            case ["project", ident, "roledetails"]:
                listed = [{"id": int(i), "name": n} for i, n in self.role_names.items()]
                return 200, listed
            case ["project", ident, "role", role]:
                space = self.projects.get(ident)
                if space is None or role not in space.roles:
                    return 404, {}
                return 200, {"id": int(role), "name": "x", "actors": space.roles[role]}
            case ["issuesecurityschemes", "7", "members"]:
                return self._level(query)
            case ["group", "member"]:
                return self._members(query)
            case ["user"]:
                found = self.accounts.get(query["accountId"])
                if found is None:
                    return 404, {}
                return 200, self._user(query["accountId"])
            case ["issue", ident]:
                return self._issue(ident, query)
            case ["issue", ident, "comment"]:
                return self._comments(ident, query)
            case ["issue", ident, "comment", cid]:
                issue = self._find(ident)
                if issue is None or cid not in issue[1].comments:
                    return 404, {}
                return 200, self._comment(cid, issue[1].comments[cid])
        return 404, {}

    def _user(self, ident: str) -> Json:
        active, kind = self.accounts.get(ident, (True, "atlassian"))
        return {
            "accountId": ident,
            "active": active,
            "accountType": kind,
            "displayName": "CLOUD-CANARY-display",
            "emailAddress": "cloud-canary-person@example.test",
        }

    def _project(self, ident: str) -> tuple[int, Json]:
        for pid, space in self.projects.items():
            if ident in (pid, space.key):
                body = {
                    "id": pid,
                    "key": space.key,
                    "name": "CLOUD-CANARY-project",
                    "description": "",
                    "projectTypeKey": "software",
                    "style": "classic",
                    "lead": {"accountId": space.lead},
                    "self": "https://elsewhere.example.test/x",
                }
                return 200, body | space.more
        return 404, {}

    def _find(self, ident: str) -> tuple[str, Issue] | None:
        for iid, issue in self.issues.items():
            if ident in (iid, issue.key):
                return iid, issue
        return None

    def _fields(self, iid: str, issue: Issue, wanted: list[str]) -> Json:
        all_fields: dict[str, Json] = {
            "project": {"id": issue.pid, "key": self.projects[issue.pid].key},
            "summary": issue.summary,
            "description": issue.description,
            "updated": issue.updated,
            "created": "2026-01-01T10:00:00.000+0000",
            "reporter": {"accountId": "100000:reporter", "displayName": "CLOUD-CANARY-rep"},
            "assignee": None,
            "security": None if issue.level is None else {"id": issue.level, "name": "x"},
        }
        all_fields.update(issue.fields)
        return {f: all_fields[f] for f in wanted if f in all_fields and f not in issue.absent}

    def _bean(self, iid: str, issue: Issue, fields: str) -> Json:
        body: Json = {"id": iid, "key": issue.key, "self": "https://elsewhere.example.test/y"}
        if fields != "id":
            body["fields"] = self._fields(iid, issue, fields.split(","))
        return body

    def _issue(self, ident: str, query: dict[str, str]) -> tuple[int, Json]:
        found = self._find(ident)
        if found is None:
            return 404, {}
        return 200, self._bean(*found, query["fields"])

    def _search(self, query: dict[str, str]) -> tuple[int, Json]:
        jql, fields = query["jql"], query["fields"]
        assert jql.startswith("project ")
        wanted = set(re.findall(r"\d+", jql.split(" AND ")[0].split(" ORDER ")[0]))
        found = [(i, s) for i, s in self.issues.items() if s.pid in wanted]
        if fields != "id":
            found = [(i, s) for i, s in found if i not in self.hidden_from_first]
        since = re.search(r'updated >= "([^"]+)"', jql)
        if self.dated and since is not None:
            floor = datetime.strptime(since[1], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            found = [
                (i, s)
                for i, s in found
                if datetime.strptime(s.updated, "%Y-%m-%dT%H:%M:%S.%f%z") >= floor
            ]
        start = int(query.get("nextPageToken", "t0")[1:])
        size = min(int(query["maxResults"]), self.page)
        chunk = found[start : start + size]
        body: Json = {"issues": [self._bean(i, s, fields) for i, s in chunk]}
        body["isLast"] = start + size >= len(found)
        if not body["isLast"]:
            body["nextPageToken"] = f"t{start + size}"
        return 200, body

    def _paged(self, query: dict[str, str], key: str, entries: list[Json]) -> Json:
        start = int(query.get("startAt", "0"))
        size = min(int(query["maxResults"]), self.page)
        chunk = entries[start : start + size]
        return {
            "startAt": start,
            "maxResults": size,
            "total": len(entries),
            "isLast": start + size >= len(entries),
            key: chunk,
        }

    def _comment(self, cid: str, comment: Comment) -> Json:
        body = {
            "id": cid,
            "body": comment.body,
            "author": {"accountId": comment.author, "displayName": "CLOUD-CANARY-author"},
            "created": "2026-01-02T10:00:00.000+0000",
            "updated": comment.updated,
        }
        if comment.visibility is not None:
            body["visibility"] = comment.visibility
        return body

    def _comments(self, ident: str, query: dict[str, str]) -> tuple[int, Json]:
        found = self._find(ident)
        if found is None:
            return 404, {}
        entries = [self._comment(c, v) for c, v in found[1].comments.items()]
        return 200, self._paged(query, "comments", entries)

    def _level(self, query: dict[str, str]) -> tuple[int, Json]:
        level = query["issueSecurityLevelId"]
        for space in self.projects.values():
            if level in space.levels:
                entries = [
                    {"id": n, "issueSecurityLevelId": int(level), "holder": holder}
                    for n, holder in enumerate(space.levels[level])
                ]
                return 200, self._paged(query, "values", entries)
        return 404, {}

    def _members(self, query: dict[str, str]) -> tuple[int, Json]:
        group = query["groupId"]
        if group not in self.groups:
            return 404, {}
        entries = [self._user(a) for a in self.groups[group]]
        return 200, self._paged(query, "values", entries)


@dataclass
class CloudTransport(ReplayTransport):
    """Serves the site's present state; ``hook`` is awaited with each URL before the answer."""

    site: Site = field(default_factory=Site)
    hook: Callable[[str], Awaitable[None]] | None = None

    async def send(self, hop: Hop) -> Replayed:
        url = hop.url.text
        if self.hook is not None:
            await self.hook(url)
        status, body, headers = self.site.answer(url)
        raw = body if type(body) is bytes else json.dumps(body).encode()
        if not any(name.lower() == "content-type" for name, _ in headers):
            headers = (("Content-Type", "application/json"), *headers)
        self.exchanges = [
            Exchange("GET", url, status, headers, raw, (("Accept", "application/json"),))
        ]
        return await super().send(hop)


def transport(site: Site) -> CloudTransport:
    return CloudTransport([], site=site)


def config(*keys: str, **more: object) -> dict[str, object]:
    found: dict[str, object] = {
        "base_url": BASE,
        "account": ACCOUNT,
        "token_ref": "jira_token",
        "projects": [{"key": k} for k in keys or ("ALPHA",)],
    }
    return found | more


def source(
    wire: CloudTransport,
    raw: Mapping[str, object] | None = None,
    *,
    limit: int | None = None,
) -> Source:
    sid = uuid.uuid4()
    fetcher = replay_fetcher(wire, source_id=sid, answers=ANSWERS)
    limits = SourceLimits() if limit is None else SourceLimits(max_item_bytes=limit)
    settings = dict(config() if raw is None else raw)
    return Source(sid, "jiracloud", settings, SecretReader(lambda _: TOKEN), limits, fetcher)


async def no_sleep(seconds: float) -> None:
    raise AssertionError("the connector slept in a test that expects no wait")


def connector(
    sleep: Callable[[float], Awaitable[None]] = no_sleep,
    clock: Callable[[], datetime] = lambda: NOW,
) -> CheckedConnector:
    registry = Registry()
    registry.register("jiracloud", lambda: JiraCloudConnector(clock, sleep))
    return registry.get("jiracloud")()


def small_site() -> Site:
    """ALPHA: browsed by the group ``g-staff`` and the role ``Developers``; ALPHA-4 has a level
    that ``g-devs`` and one account hold; comment 30002 is restricted to the group ``g-testers``
    and 30003 to the role ``Developers``. BETA is browsed by ``g-staff``."""
    site = Site()
    site.groups = {
        "g-staff": ["100000:bob", "100000:cat"],
        "g-devs": ["100000:ann"],
        "g-testers": ["100000:ann", "100000:cat"],
    }
    people = ("ann", "bob", "cat", "dan", "lead", "reporter", "author")
    site.accounts = {f"100000:{n}": (True, "atlassian") for n in people}
    role = [{"type": "atlassian-group-role-actor", "actorGroup": {"groupId": "g-devs"}}]
    levels = {"11000": [group_holder("g-devs"), user_holder("100000:dan")]}
    site.projects = {
        "10000": Space(
            "ALPHA",
            [group_holder("g-staff"), role_holder("10100"), user_holder("100000:dan")],
            levels,
            {"10100": role},
        ),
        "10001": Space("BETA", [group_holder("g-staff")]),
    }
    for number in (1, 2, 3, 4):
        site.issues[f"2000{number}"] = Issue(f"ALPHA-{number}", "10000")
    site.issues["21001"] = Issue("BETA-1", "10001")
    site.issues["20001"].comments = {
        "30001": Comment(),
        "30002": Comment(visibility={"type": "group", "identifier": "g-testers", "value": "n"}),
    }
    site.issues["20003"].comments = {
        "30003": Comment(visibility={"type": "role", "value": "Developers"})
    }
    site.issues["20004"].level = "11000"
    site.issues["20004"].comments = {"30004": Comment()}
    return site
