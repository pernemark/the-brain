"""A synthetic Confluence Cloud site served through ``ReplayTransport`` (M06-15 tests).

Synthetic: every key, title, id, account, group and body is invented; the hosts are under
``example.test`` (RFC 6761). The shapes follow the public reference of the Confluence Cloud REST
API, versions 1 and 2. Lists give at most ``page_size`` entries and a ``next`` link to another
host, so only its cursor can be of use.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlsplit
from uuid import uuid4

from brain.connectors.confluencecloud.connector import ConfluenceCloudConnector
from brain.connectors.confluencecloud.instance import instance_key
from brain.connectors.confluencecloud.principal_policy import (
    group_principal,
    licensed_principal,
    user_principal,
)
from brain.core.connector_api import CheckedConnector, Source, SourceLimits
from brain.core.fetch_adapters import Hop
from brain.core.fetch_values import authorization
from brain.core.secret_refs import SecretReader
from brain.testing.fake_fetch import (
    FAKE_PUBLIC_ADDRESS,
    Replayed,
    ReplayTransport,
    SentHop,
    replay_fetcher,
)

BASE = "https://site.example.test"
GATEWAY = "https://gateway.example.test/ex/confluence/site-1"
MEDIA = "https://media.example.test"
INSTANCE = instance_key(BASE)
ACCOUNT = "bot.CANARY-ACCOUNT@example.test"
TOKEN = "CANARY-TOKEN-synthetic"
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
JSON = (("Content-Type", "application/json"),)
SIGNED = "CANARY-SIGNATURE"


def group(name: str) -> str:
    found = group_principal(INSTANCE, name)
    assert found is not None
    return found.value


def user(ident: str) -> str:
    found = user_principal(INSTANCE, ident)
    assert found is not None
    return found.value


def licensed() -> str:
    found = licensed_principal(INSTANCE)
    assert found is not None
    return found.value


@dataclass
class Node:
    id: str
    type: str
    space: str
    title: str
    parent: str | None = None
    status: str = "current"
    version: int = 1
    body: str = "<p>synthetic</p>"
    state: str = "OPEN"
    readers: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Attachment:
    id: str
    holder: str
    title: str
    version: int = 1
    media: str = "text/plain"
    data: bytes = b"synthetic attachment"
    status: str = "current"


@dataclass
class Model:
    spaces: dict[str, dict[str, str]] = field(default_factory=dict)  # by key
    nodes: dict[str, Node] = field(default_factory=dict)
    attachments: dict[str, Attachment] = field(default_factory=dict)
    mode: str = "PRE_ROLES"
    grants: list[tuple[str, str]] = field(default_factory=list)  # (kind, id) who view a space
    groups: dict[str, list[str]] = field(default_factory=dict)
    users: dict[str, dict[str, Any]] = field(default_factory=dict)

    def space_of(self, key: str, ident: str, type_: str = "global") -> None:
        self.spaces[key] = {
            "id": ident,
            "key": key,
            "name": f"Space {key}",
            "type": type_,
            "status": "current",
        }

    def add(self, ident: str, type_: str, title: str, space: str = "ENG", **more: Any) -> Node:
        node = Node(ident, type_, self.spaces[space]["id"], title, **more)
        self.nodes[ident] = node
        return node

    def attach(self, ident: str, holder: str, title: str, **more: Any) -> Attachment:
        made = Attachment(ident, holder, title, **more)
        self.attachments[ident] = made
        return made

    def person(self, ident: str, guest: bool = False, status: str = "active") -> None:
        self.users[ident] = {"guest": guest, "status": status, "type": "atlassian"}


def small_model() -> Model:
    """Space ENG: page 10 under folder 5, page 11 under page 10, blog post 20, an attachment of
    page 10. The space is viewed by the group ``staff`` and by ``u-ann``."""
    model = Model()
    model.space_of("ENG", "900")
    model.add("5", "folder", "Folder")
    model.add("10", "page", "Design notes", parent="5", version=3)
    model.add("11", "page", "Child", parent="10")
    model.add("20", "blogpost", "News", body="<p>news</p>")
    model.attach("att30", "10", "plan.txt", version=2)
    model.grants = [("group", "staff"), ("user", "u-ann")]
    model.groups = {"staff": ["u-bob", "u-cat"], "leads": ["u-cat", "u-dan"]}
    for person in ("u-ann", "u-bob", "u-cat", "u-dan"):
        model.person(person)
    return model


Hook = Callable[[str], Awaitable[None]]
Reply = tuple[int, tuple[tuple[str, str], ...], bytes]


def _json(body: object, status: int = 200) -> Reply:
    return status, JSON, json.dumps(body).encode()


def _error(status: int, headers: tuple[tuple[str, str], ...] = ()) -> Reply:
    return status, (("Content-Type", "text/html"), *headers), b"<html>CANARY-BODY error</html>"


class Cloud(ReplayTransport):
    """Serves ``model``'s present state.

    ``fail`` answers a path holding the text with that status; ``limit`` gives the headers of a
    429 for a path, or None; ``enforce`` shows the account only what no view restriction of it or
    of anything above it leaves it out of; ``tamper`` changes the decoded body of a path before it
    is sent; ``hook`` is awaited with each path first."""

    def __init__(self, model: Model, api: str = BASE) -> None:
        super().__init__([])
        self.model = model
        self.api = api
        self.page_size = 2
        self.fail: dict[str, int] = {}
        self.limit: Callable[[str], tuple[tuple[str, str], ...] | None] | None = None
        self.tamper: Callable[[str, dict[str, str], Any], Any] | None = None
        self.hook: Hook | None = None
        self.base_link: str | None = BASE + "/wiki"
        self.account: dict[str, Any] | None = {"type": "known", "accountId": "u-bot"}
        self.redirect: str | None = None  # where a download is redirected to
        self.redirect_again = False
        self.enforce = False

    def paths(self) -> list[str]:
        return [urlsplit(sent.url).path for sent in self.sent]

    async def send(self, hop: Hop) -> Replayed:
        url = hop.url.text
        headers = list(hop.headers)
        if hop.credential is not None:
            headers.append(("Authorization", authorization(hop.credential)))
        self.sent.append(SentHop(hop.method, url, hop.addresses[0], tuple(headers), hop.body))
        parts = urlsplit(url)
        path, query = parts.path, dict(parse_qsl(parts.query))
        if self.hook is not None:
            await self.hook(path)
        return Replayed(*self._answer(hop, f"{parts.scheme}://{parts.netloc}", path, query))

    def _answer(self, hop: Hop, origin: str, path: str, query: dict[str, str]) -> Reply:
        limited = None if self.limit is None else self.limit(path)
        if limited is not None:
            return _error(429, limited)
        for text, code in self.fail.items():
            if text in path:
                return _error(code)
        if origin == MEDIA:
            return self._media(path)
        prefix = urlsplit(self.api).path
        assert path.startswith(prefix + "/wiki/"), path
        path = path.removeprefix(prefix + "/wiki")
        names = [unquote(p) for p in path.strip("/").split("/")]
        if names[-1] == "download":
            target = self.redirect or f"{MEDIA}/file/{names[-2]}?sig={SIGNED}"
            return 302, (("Location", target),), b""
        if names[:2] == ["api", "v2"]:
            body = self._v2(hop, names[2:], query)
        else:
            assert names[:2] == ["rest", "api"], path
            body = self._v1(names[2:], query)
        if body is None:
            return _error(404)
        if self.tamper is not None:
            body = self.tamper(path, query, body)
            if isinstance(body, tuple):
                return body
        return _json(body)

    def _media(self, path: str) -> Reply:
        if self.redirect_again:
            return 302, (("Location", f"{MEDIA}/again?sig={SIGNED}"),), b""
        found = self.model.attachments[path.rsplit("/", 1)[1]]
        return 200, (("Content-Type", found.media),), found.data

    def _links(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        links = dict(extra or {})
        if self.base_link is not None:
            links["base"] = self.base_link
        return links

    def _list(self, entries: list[Any], query: dict[str, str]) -> dict[str, Any]:
        start = int(query.get("cursor", "c=0").removeprefix("c="))
        size = min(int(query.get("limit", "25")), self.page_size)
        chunk = entries[start : start + size]
        links = self._links()
        if start + size < len(entries):
            cursor = quote(f"c={start + size}", safe="")
            links["next"] = f"https://elsewhere.example.test/next?cursor={cursor}&limit=999"
        return {"results": chunk, "_links": links}

    def _webui(self, space_id: str, tail: str) -> str:
        key = next(k for k, s in self.model.spaces.items() if s["id"] == space_id)
        return f"/spaces/{key}/{tail}"

    def content(self, node: Node, body: bool = False) -> dict[str, Any]:
        kind = "pages" if node.type == "page" else "blog"
        found: dict[str, Any] = {
            "id": node.id,
            "status": node.status,
            "title": node.title,
            "spaceId": node.space,
            "version": {"number": node.version},
            "_links": self._links({"webui": self._webui(node.space, f"{kind}/{node.id}")}),
        }
        if node.type == "page":
            found["parentId"] = node.parent  # null at the top, as the reference has it
        if node.parent is not None:
            found["parentId"] = node.parent
            found["parentType"] = self.model.nodes[node.parent].type
        if body:
            found["body"] = {"storage": {"representation": "storage", "value": node.body}}
        return found

    def attachment(self, made: Attachment) -> dict[str, Any]:
        holder = self.model.nodes[made.holder]
        key = "pageId" if holder.type == "page" else "blogPostId"
        webui = self._webui(holder.space, f"pages/{holder.id}?preview={made.id}")
        return {
            "id": made.id,
            "status": made.status,
            "title": made.title,
            key: made.holder,
            "mediaType": made.media,
            "fileSize": len(made.data),
            "version": {"number": made.version},
            "_links": self._links({"webui": webui}),
        }

    def seen(self, node: Node) -> bool:
        """Whether the connector's account may read ``node`` (only asked when ``enforce``)."""
        if not self.enforce:
            return True
        mine = {("user", "u-bot")}
        mine |= {("group", g) for g, who in self.model.groups.items() if "u-bot" in who}
        return all(
            n.state != "VIEW_RESTRICTED" or mine & set(n.readers)
            for n in (*self.chain(node.id), node)
        )

    def chain(self, ident: str) -> list[Node]:
        """What stands above ``ident``, top first."""
        found: list[Node] = []
        parent = self.model.nodes[ident].parent
        while parent is not None:
            found.insert(0, self.model.nodes[parent])
            parent = found[0].parent
        return found

    def _v2(self, hop: Hop, names: list[str], query: dict[str, str]) -> Any:
        model = self.model
        head = names[0]
        if head == "users-bulk":
            assert hop.method == "POST"
            asked = json.loads(hop.body)["accountIds"]
            found = [
                {
                    "accountId": a,
                    "accountStatus": model.users[a]["status"],
                    "accountType": model.users[a]["type"],
                    "isExternalCollaborator": model.users[a]["guest"],
                    "displayName": "CANARY-NAME",
                    "email": "canary@example.test",
                }
                for a in asked
                if a in model.users
            ]
            return {"results": found, "_links": self._links()}
        assert hop.method == "GET"
        if head == "space-role-mode":
            return {"mode": model.mode}
        if head == "space-roles":
            roles = [
                {"id": "r-view", "spacePermissions": ["read/space"]},
                {"id": "r-other", "spacePermissions": ["create/page"]},
            ]
            return self._list(roles, query)
        if head == "spaces":
            return self._spaces(names[1:], query)
        if head == "attachments":
            made = model.attachments.get(names[1])
            if made is None or not self.seen(model.nodes[made.holder]):
                return None
            return self.attachment(made)
        node = model.nodes.get(names[1])
        if node is None or node.type + "s" != head or not self.seen(node):
            return None
        if len(names) == 2:
            return self.content(node, query.get("body-format") == "storage")
        if names[2] == "ancestors":
            above = self.chain(node.id)
            size = min(int(query.get("limit", "25")), self.page_size)
            listed = [{"id": n.id, "type": n.type} for n in above[-size:]]
            return {"results": listed, "_links": self._links()}
        if names[2] == "restriction-state":
            return {"state": node.state}
        assert names[2] == "permissions"
        entries = [
            {"operation": "read", "principal": {"principalType": k, "principalId": i}}
            for k, i in node.readers
        ]
        return self._list(entries, query)

    def _spaces(self, names: list[str], query: dict[str, str]) -> Any:
        model = self.model
        if not names:
            found = [s for k, s in model.spaces.items() if k == query["keys"]]
            return {"results": found, "_links": self._links()}
        space = next((s for s in model.spaces.values() if s["id"] == names[0]), None)
        if space is None:
            return None
        if len(names) == 1:
            return {**space, "_links": self._links()}
        if names[1] in ("pages", "blogposts"):
            entries = [
                self.content(n)
                for n in model.nodes.values()
                if n.space == space["id"]
                and n.type + "s" == names[1]
                and n.status == "current"
                and self.seen(n)
            ]
            return self._list(entries, query)
        if names[1] == "permissions":
            entries = [
                {
                    "principal": {"type": kind, "id": ident},
                    "operation": {"key": "read", "targetType": "space"},
                }
                for kind, ident in model.grants
            ]
            return self._list(entries, query)
        assert names[1] == "role-assignments"
        assigned = [
            {
                "principal": {"principalType": kind.upper(), "principalId": ident},
                "roleId": "r-view",
            }
            for kind, ident in model.grants
        ]
        return self._list(assigned, query)

    def result(self, type_: str, item: Node | Attachment, expanded: bool) -> dict[str, Any]:
        holder = item if isinstance(item, Node) else self.model.nodes[item.holder]
        found: dict[str, Any] = {
            "id": item.id,
            "type": type_,
            "status": item.status,
            "title": item.title,
        }
        if expanded:
            key = next(k for k, s in self.model.spaces.items() if s["id"] == holder.space)
            found["space"] = {"key": key}
            found["version"] = {"number": item.version}
            if isinstance(item, Attachment):
                found["container"] = {
                    "id": holder.id,
                    "type": holder.type,
                    "status": holder.status,
                    "title": holder.title,
                }
        return found

    def _v1(self, names: list[str], query: dict[str, str]) -> Any:
        model = self.model
        if names == ["user", "current"]:
            return None if self.account is None else dict(self.account)
        if names[0] == "group":
            members = model.groups.get(names[1])
            if members is None:
                return None
            start, limit = int(query["start"]), min(int(query["limit"]), self.page_size)
            chunk = [
                {"accountId": a, "isExternalCollaborator": model.users[a]["guest"]}
                for a in members[start : start + limit]
            ]
            return {"results": chunk, "size": len(chunk), "limit": limit, "_links": {}}
        assert names == ["content", "search"]
        cql = query["cql"]
        keys = re.findall(r'"([A-Z0-9]+)"', cql.split(" and ")[0])
        spaces = [model.spaces[k]["id"] for k in keys if k in model.spaces]
        expanded = "expand" in query
        found = []
        if "type in" in cql:
            for node in model.nodes.values():
                if node.type in ("page", "blogpost") and node.space in spaces and self.seen(node):
                    found.append(self.result(node.type, node, expanded))
        for made in model.attachments.values():
            holder = model.nodes[made.holder]
            if holder.space in spaces and self.seen(holder):
                found.append(self.result("attachment", made, expanded))
        return self._list(found, query)


def config(*keys: str, api: str = BASE) -> dict[str, object]:
    made: dict[str, object] = {
        "base_url": BASE,
        "account": ACCOUNT,
        "token_ref": "cloud_token",
        "spaces": [{"key": key} for key in keys or ("ENG",)],
    }
    if api != BASE:
        made["api_base_url"] = api
    return made


def fetcher_of(cloud: Cloud, source_id: Any = None) -> Any:
    hosts = ("site.example.test", "gateway.example.test", "media.example.test")
    answers = dict.fromkeys(hosts, (FAKE_PUBLIC_ADDRESS,))
    answers["internal.example.test"] = ("10.0.0.7",)
    return replay_fetcher(cloud, source_id=source_id, answers=answers)


def source(
    cloud: Cloud,
    *keys: str,
    raw: dict[str, object] | None = None,
    limit: int | None = None,
) -> Source:
    limits = SourceLimits() if limit is None else SourceLimits(max_item_bytes=limit)
    settings = raw if raw is not None else config(*keys, api=cloud.api)
    reader = SecretReader(lambda _: TOKEN)
    sid = uuid4()
    return Source(sid, "confluencecloud", settings, reader, limits, fetcher_of(cloud, sid))


async def never_sleep(seconds: float) -> None:
    raise AssertionError("the connector slept")


def connector(sleep: Callable[[float], Awaitable[None]] = never_sleep) -> ConfluenceCloudConnector:
    return ConfluenceCloudConnector(lambda: NOW, sleep)


def checked(sleep: Callable[[float], Awaitable[None]] = never_sleep) -> CheckedConnector:
    return CheckedConnector(connector(sleep), "confluencecloud", frozenset({"confluencecloud"}))
