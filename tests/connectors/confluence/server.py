"""A synthetic Confluence Data Center site served through ``ReplayTransport`` (M06-2 tests).

Synthetic: every key, title, id, user, group and body is invented; the host is under
``example.test`` (RFC 6761) with a context path. Shapes follow the public "Confluence Data Center
REST API" reference (9.0.0) and "Advanced searching using CQL", as ``fixtures/README.md`` says.
URLs are built here independently of the connector (every path segment and query value
percent-encoded with nothing safe), so an encoding change in the connector makes a request no
exchange matches.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from brain.connectors.confluence.access_model import Grants, UserGrant, UserState
from brain.connectors.confluence.access_reads import SpaceGrants
from brain.connectors.confluence.client import Client
from brain.connectors.confluence.connector import ConfluenceConnector, Undocumented
from brain.connectors.confluence.connector import factory as connector_factory
from brain.connectors.confluence.instance import instance_key
from brain.connectors.confluence.principal_policy import group_principal, user_principal
from brain.connectors.confluence.space_reads import DocumentedReads
from brain.core.connector_api import CheckedConnector, Registry, Source, SourceLimits
from brain.core.fetch_adapters import Hop
from brain.core.fetch_policy import parse_url
from brain.core.secret_refs import SecretReader
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport, replay_fetcher

ORIGIN = "https://wiki.example.test"
CONTEXT = "/confluence"
BASE = ORIGIN + CONTEXT
INSTANCE = instance_key(BASE)
TOKEN = "CONF-CANARY-0-synthetic-token"
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
MANY = 100_000
SEARCH_EXPAND = "space,version,container,container.space"
PAGE_FETCH = "body.storage,version,space"
ATTACHMENT_FETCH = "version,space,container,container.space"
PAGE_READ = "space,version,ancestors"
CONTAINER_READ = "space,ancestors"
RESTRICTION_EXPAND = "read.restrictions.user,read.restrictions.group"
JSON = (("Content-Type", "application/json"),)
ACCEPT = (("Accept", "application/json"),)
TYPES = ("page", "blogpost", "attachment")
ELSEWHERE = "https://elsewhere.example.test/CONF-CANARY-50"
Json = Any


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
    url = BASE + "/rest/api/" + "/".join(quote(part, safe="") for part in parts)
    pairs = [f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in query]
    if pairs:
        url += "?" + "&".join(pairs)
    return parse_url(url).text


def reply(url: str, body: Json, status: int = 200, times: int = MANY) -> Exchange:
    raw = body if type(body) is bytes else json.dumps(body).encode()
    return Exchange("GET", url, status, JSON, raw, ACCEPT, times)


def status(url: str, code: int, times: int = MANY, media: str = "text/html") -> Exchange:
    body = b"<html>CONF-CANARY-99 error page</html>"
    return Exchange("GET", url, code, (("Content-Type", media),), body, (), times)


def discover_cql(key: str, kind: str) -> str:
    return f'space = "{key}" and type = {kind} order by created asc'


def changes_cql(keys: Sequence[str], since: str | None = None) -> str:
    spaces = ", ".join(f'"{k}"' for k in keys)
    cql = f"space in ({spaces}) and type in (page, blogpost, attachment)"
    if since is not None:
        cql += f' and lastmodified >= "{since}"'
    return cql + " order by lastmodified asc"


def search_url(cql: str, start: int, limit: int = 100) -> str:
    query = [("cql", cql), ("expand", SEARCH_EXPAND), ("start", str(start))]
    return api("content", "search", query=[*query, ("limit", str(limit))])


def search_page(
    cql: str,
    start: int,
    results: list[Json],
    *,
    total: int | str | None = None,
    more: bool = False,
    times: int = MANY,
    override: Mapping[str, Json] | None = None,
    **extra: Json,
) -> Exchange:
    """One search page asked at ``start``; ``totalSize`` defaults to ``start`` + the count, and
    ``"absent"`` leaves it out; ``more`` adds a ``next`` link pointing elsewhere."""
    body: dict[str, Json] = {"results": results, "start": start, "limit": 100}
    body["size"] = len(results)
    body["totalSize"] = start + len(results) if total is None else total
    if body["totalSize"] == "absent":
        del body["totalSize"]
    body["_links"] = {"base": ELSEWHERE, "context": "/CONF-CANARY-51"}
    if more:
        body["_links"]["next"] = ELSEWHERE + "/rest/api/content/search?start=999"
    body.update(extra)
    body.update(override or {})
    return reply(search_url(cql, start), body, times=times)


def search(cql: str, results: list[Json], size: int = 100, total: bool = True) -> list[Exchange]:
    found = []
    start = 0
    while True:
        chunk = results[start : start + size]
        more = start + len(chunk) < len(results)
        page = search_page(cql, start, chunk, total=len(results) if total else "absent", more=more)
        found.append(page)
        start += len(chunk)
        if not more:
            return found


def space_body(key: str, **more: Json) -> Json:
    body = {"id": 98000, "key": key, "name": f"CONF-CANARY-1 {key}", "type": "global"}
    body.update({"status": "current", "_links": {"webui": ELSEWHERE}})
    body.update(more)
    return body


def page(ident: str, key: str, title: str = "", **more: Json) -> Json:
    body = {
        "id": ident,
        "type": "page",
        "status": "current",
        "title": title or f"CONF-CANARY-2 page {ident}",
        "space": {"key": key, "name": "CONF-CANARY-3"},
        "version": {"number": 3, "when": "2026-01-01T10:00:00.000Z"},
        "ancestors": [],
        "body": {
            "storage": {"value": f"<p>CONF-CANARY-4 body {ident}</p>", "representation": "storage"}
        },
        "_links": {"webui": ELSEWHERE, "self": ELSEWHERE},
    }
    body.update(more)
    return body


def blog(ident: str, key: str, **more: Json) -> Json:
    return page(ident, key, type="blogpost", title=f"CONF-CANARY-5 blog {ident}", **more)


def attachment(ident: str, container: Json, name: str = "", **more: Json) -> Json:
    holder = {k: container[k] for k in ("id", "type", "status", "title", "space")}
    file_name = name or f"CONF-CANARY-6-{ident}.txt"
    body = {
        "id": ident,
        "type": "attachment",
        "status": "current",
        "title": file_name,
        "space": container["space"],
        "version": {"number": 1},
        "container": holder,
        "metadata": {"mediaType": "text/plain"},
        "_links": {
            "download": f"{CONTEXT}/download/attachments/{container['id']}/{quote(file_name)}"
            "?version=1&api=v2",
            "webui": ELSEWHERE,
        },
    }
    body.update(more)
    return body


def restriction(users: Sequence[str] = (), groups: Sequence[str] = (), **listing: Json) -> Json:
    """A ``byOperation`` restriction object; ``listing`` overrides fields of both listings."""

    def part(entries: list[Json]) -> Json:
        body = {"results": entries, "start": 0, "limit": 200, "size": len(entries), "_links": {}}
        body.update(listing)
        return body

    user_entries = [
        {"type": "known", "userKey": key, "username": f"CONF-CANARY-7-{key}"} for key in users
    ]
    group_entries = [{"type": "group", "name": name} for name in groups]
    return {
        "read": {
            "operation": "read",
            "restrictions": {"user": part(user_entries), "group": part(group_entries)},
        },
        "update": {"operation": "update", "_expandable": {"restrictions": ""}},
        "_links": {"base": ELSEWHERE},
    }


@dataclass
class FakeSite:
    """One synthetic site: spaces, content, restrictions, group members and downloads."""

    spaces: dict[str, Json] = field(default_factory=dict)
    contents: list[Json] = field(default_factory=list)
    restrictions: dict[str, Json] = field(default_factory=dict)
    groups: dict[str, list[str]] = field(default_factory=dict)
    # space key -> groups that may view it (9.1 on); a space left out answers 404, as before 9.1
    viewers: dict[str, list[str]] = field(default_factory=dict)
    downloads: dict[str, bytes] = field(default_factory=dict)
    extra: list[Exchange] = field(default_factory=list)

    def exchanges(self) -> list[Exchange]:
        found = list(self.extra)
        for key, body in self.spaces.items():
            found.append(reply(api("space", key), body))
            if key in self.viewers:
                found += space_permissions(key, self.viewers[key])
            else:
                found.append(status(api("space", key, "permissions"), 404))
            for kind in TYPES:
                mine = [c for c in self.contents if c["space"]["key"] == key and c["type"] == kind]
                found += search(discover_cql(key, kind), mine)
        listed = [c for c in self.contents if c["space"]["key"] in self.spaces]
        found += search(changes_cql(list(self.spaces)), listed, total=False)
        for body in self.contents:
            found += self._content(body)
        for name, members in self.groups.items():
            found += member_pages(name, members)
        for link, data in self.downloads.items():
            found.append(Exchange("GET", parse_url(ORIGIN + link).text, 200, (), data, (), MANY))
        return found

    def _content(self, body: Json) -> list[Exchange]:
        ident = str(body["id"])
        kind = body["type"]
        found = []
        if kind == "attachment":
            found.append(reply(api("content", ident, query=[("expand", ATTACHMENT_FETCH)]), body))
            if "_links" in body and "download" in body["_links"]:
                link = body["_links"]["download"]
                data = f"CONF-CANARY-8 bytes of {ident}".encode()
                if link.startswith("/") and "\\" not in link:
                    url = parse_url(ORIGIN + link).text
                    found.append(Exchange("GET", url, 200, (), data, (), MANY))
        else:
            fetched = {k: v for k, v in body.items() if k != "ancestors"}
            found.append(reply(api("content", ident, query=[("expand", PAGE_FETCH)]), fetched))
            read = {k: v for k, v in body.items() if k != "body"}
            found.append(reply(api("content", ident, query=[("expand", PAGE_READ)]), read))
            found.append(reply(api("content", ident, query=[("expand", CONTAINER_READ)]), read))
        rule = self.restrictions.get(ident, restriction())
        url = api(
            "content", ident, "restriction", "byOperation", query=[("expand", RESTRICTION_EXPAND)]
        )
        found.append(status(url, rule) if type(rule) is int else reply(url, rule))
        return found


def member_pages(name: str, members: Sequence[str], size: int = 200) -> list[Exchange]:
    found = []
    start = 0
    while True:
        chunk = members[start : start + size]
        more = start + len(chunk) < len(members)
        entries = [{"type": "known", "userKey": key, "username": "CONF-CANARY-9"} for key in chunk]
        body: dict[str, Json] = {
            "results": entries,
            "start": start,
            "limit": size,
            "size": len(chunk),
        }
        body["_links"] = {"next": ELSEWHERE} if more else {}
        query = [("start", str(start)), ("limit", str(size))]
        found.append(reply(api("group", name, "member", query=query), body))
        start += len(chunk)
        if not more:
            return found


def permission(
    key: str, name: str, kind: str = "group", operation: str = "read", target: str = "space"
) -> Json:
    """One entry of a space permission listing, in the shape of the 9.1 reference."""
    return {
        "operation": {"targetType": target, "operationKey": operation},
        "subject": {"displayName": name, "type": kind},
        "spaceKey": key,
    }


def space_permissions(key: str, viewers: Sequence[str]) -> list[Exchange]:
    """The whole listing, no anonymous visitor, and the answer for each group."""
    parts = ("space", key, "permissions")
    found = [
        reply(api(*parts), [permission(key, name) for name in viewers]),
        reply(api(*parts, "anonymous"), []),
    ]
    for name in viewers:
        found.append(reply(api(*parts, "group", name), [permission(key, name)]))
    return found


def config(*keys: str, base: str = BASE) -> dict[str, object]:
    return {"base_url": base, "token_ref": "confluence_token", "spaces": [{"key": k} for k in keys]}


def source(
    transport: ReplayTransport,
    *keys: str,
    base: str = BASE,
    limit: int | None = None,
    raw: Mapping[str, object] | None = None,
    secret: Callable[[str], str] | None = None,
) -> Source:
    sid = uuid.uuid4()
    fetcher = replay_fetcher(transport, source_id=sid)
    limits = SourceLimits() if limit is None else SourceLimits(max_item_bytes=limit)
    settings = dict(raw) if raw is not None else config(*keys, base=base)
    reader = SecretReader(secret or (lambda _: TOKEN))
    return Source(sid, "confluence", settings, reader, limits, fetcher)


def grants(users: Sequence[str] = (), groups: Sequence[str] = (), complete: bool = True) -> Grants:
    return Grants(tuple(UserGrant(u, None) for u in users), tuple(groups), complete)


@dataclass
class Reads:
    """A synthetic ``PermissionReads``: space grants by key and user states by key."""

    spaces: dict[str, SpaceGrants] = field(default_factory=dict)
    active: dict[str, bool] = field(default_factory=dict)
    states_at: datetime = NOW
    calls: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)

    async def space_grants(self, client: Client, source: Source, space_key: str) -> SpaceGrants:
        self.calls.append(("space", (space_key,)))
        found = self.spaces.get(space_key)
        if found is None:
            return SpaceGrants(grants(groups=["staff"]), False, NOW)
        return found

    async def user_states(self, source: Source, user_keys: Sequence[str]) -> Sequence[UserState]:
        self.calls.append(("states", tuple(user_keys)))
        return tuple(
            UserState(k, self.active[k], self.states_at) for k in user_keys if k in self.active
        )


def connector(
    reads: Reads | None = None, clock: Callable[[], datetime] | None = None
) -> CheckedConnector:
    """The checked connector with a fixed clock; without ``reads``, the factory's reads."""
    registry = Registry()
    ticks = clock or (lambda: NOW)
    given = DocumentedReads(Undocumented()) if reads is None else reads
    registry.register("confluence", lambda: ConfluenceConnector(given, ticks))
    return registry.get("confluence")()


def factory() -> CheckedConnector:
    registry = Registry()
    registry.register("confluence", connector_factory)
    return registry.get("confluence")()


def serve(site: FakeSite, *extra: Exchange) -> ReplayTransport:
    return ReplayTransport([*extra, *site.exchanges()])


@dataclass
class FaultyTransport(ReplayTransport):
    """A replay transport that raises ``faults[url]`` (a fetch-layer error) for that URL."""

    faults: dict[str, Exception] = field(default_factory=dict)

    async def send(self, hop: Hop) -> Replayed:
        fault = self.faults.get(hop.url.text)
        if fault is not None:
            self.asked.append(hop)
            raise fault
        return await super().send(hop)


def faulty(site: FakeSite, faults: Mapping[str, Exception], *extra: Exchange) -> FaultyTransport:
    return FaultyTransport([*extra, *site.exchanges()], faults=dict(faults))


def basic_site() -> FakeSite:
    """Space ALPHA: a root page, its child, a blog post and an attachment of the child."""
    root = page("1001", "ALPHA")
    child = page("1002", "ALPHA", ancestors=[_ancestor(root)])
    post = blog("1003", "ALPHA")
    att = attachment("att2001", child)
    return FakeSite(spaces={"ALPHA": space_body("ALPHA")}, contents=[root, child, post, att])


def _ancestor(body: Json) -> Json:
    return {k: body[k] for k in ("id", "type", "status", "title")}


def ancestor(body: Json) -> Json:
    return _ancestor(body)
