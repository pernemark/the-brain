"""A stateful model of the synthetic Confluence site of ``server.py`` (M06-3 decision 4).

Synthetic: every key, id, title, user, group and body is invented. A kit step or an engine test
changes this model, never an exchange by hand; ``LiveTransport`` serves the model's present state
for each request. Content search filters by the ``lastmodified`` of the CQL date it is asked with
(read as UTC, at minute precision), ordered by it. Restrictions, group members and user states make
no version, as in Confluence.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from brain.connectors.confluence.access_model import Grants, UserGrant, UserState
from brain.connectors.confluence.access_reads import SpaceGrants
from brain.connectors.confluence.client import Client
from brain.core.connector_api import Source
from brain.core.fetch_adapters import Hop
from brain.core.fetch_policy import parse_url
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport

from .server import (
    ATTACHMENT_FETCH,
    CONTAINER_READ,
    CONTEXT,
    ELSEWHERE,
    ORIGIN,
    PAGE_FETCH,
    PAGE_READ,
    FakeSite,
    ancestor,
    api,
    attachment,
    changes_cql,
    page,
    reply,
    restriction,
    search,
    space_body,
    status,
)

SINCE = re.compile(r'lastmodified >= "([^"]+)"')
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass
class Node:
    """A page, blog post or attachment. ``holder`` is a page's parent or an attachment's page."""

    ident: str
    kind: str
    space: str
    title: str
    modified: datetime
    holder: str | None = None
    version: int = 1
    trashed: bool = False
    denied: bool = False
    size: int | None = None


@dataclass
class Model:
    configured: tuple[str, ...] = ("ALPHA", "BETA")
    stamp: Callable[[], datetime] = lambda: EPOCH
    spaces: list[str] = field(default_factory=lambda: ["ALPHA", "BETA", "GAMMA"])
    nodes: dict[str, Node] = field(default_factory=dict)
    # ident -> (users, groups, listing overrides) of its view restriction
    restrictions: dict[str, tuple[list[str], list[str], dict[str, Any]]] = field(
        default_factory=dict
    )
    groups: dict[str, list[str]] = field(default_factory=dict)
    viewers: dict[str, list[str]] = field(default_factory=dict)  # as ``FakeSite.viewers``
    bodies: dict[str, str] = field(default_factory=dict)  # ident -> storage body, if not made up
    cut: set[str] = field(default_factory=set)  # groups whose member listing is cut short
    no_chain: set[str] = field(default_factory=set)  # reads of these pages omit ``ancestors``
    change_page: int = 100

    # --- changes to the site --------------------------------------------------------------------

    def add(
        self, ident: str, space: str, holder: str | None = None, title: str = "", kind: str = "page"
    ) -> None:
        title = title or f"CONF-CANARY-2 {kind} {ident}"
        self.nodes[ident] = Node(ident, kind, space, title, self.stamp(), holder)

    def attach(self, ident: str, holder: str, size: int | None = None) -> None:
        space = self.nodes[holder].space
        name = f"CONF-CANARY-6-{ident}.txt"
        self.nodes[ident] = Node(ident, "attachment", space, name, self.stamp(), holder, size=size)

    def edit(self, ident: str) -> None:
        node = self.nodes[ident]
        node.version += 1
        node.modified = self.stamp()

    def move(self, ident: str, space: str | None = None, parent: str | None = None) -> None:
        """A move: no new version. The children and attachments of ``ident`` move with it."""
        node = self.nodes[ident]
        node.holder = parent
        target = space or (self.nodes[parent].space if parent else node.space)
        for found in [node, *self._below(ident)]:
            found.space = target

    def trash(self, ident: str, trashed: bool = True) -> None:
        self.nodes[ident].trashed = trashed

    def restrict(
        self, ident: str, users: Sequence[str] = (), groups: Sequence[str] = (), **listing: Any
    ) -> None:
        self.restrictions[ident] = (list(users), list(groups), listing)

    def unrestrict(self, ident: str) -> None:
        self.restrictions.pop(ident, None)

    def rename_group(self, old: str, new: str) -> None:
        self.groups[new] = self.groups.pop(old)
        for _, groups, _ in self.restrictions.values():
            groups[:] = [new if name == old else name for name in groups]

    def _below(self, ident: str) -> list[Node]:
        found: list[Node] = []
        for node in self.nodes.values():
            if node.holder == ident:
                found += [node, *self._below(node.ident)]
        return found

    # --- the site as served ---------------------------------------------------------------------

    def _chain(self, node: Node) -> list[Node]:
        """The page ancestors of ``node``, root first."""
        if node.holder is None:
            return []
        parent = self.nodes[node.holder]
        return [*self._chain(parent), parent]

    def body(self, ident: str) -> Any:
        node = self.nodes[ident]
        if node.kind == "attachment":
            assert node.holder is not None
            made = attachment(node.ident, self.body(node.holder), node.title)
            made["_links"]["download"] = self._link(node)
        else:
            above = [ancestor(self.body(found.ident)) for found in self._chain(node)]
            made = page(node.ident, node.space, node.title, type=node.kind, ancestors=above)
            made["title"] = node.title
            text = self.bodies.get(ident, f"<p>CONF-CANARY-4 {ident} v{node.version}</p>")
            made["body"]["storage"]["value"] = text
        if ident in self.no_chain:
            del made["ancestors"]
        made["status"] = "trashed" if node.trashed else "current"
        made["version"] = {"number": node.version}
        return made

    def _link(self, node: Node) -> str:
        name = quote(node.title)
        return f"{CONTEXT}/download/attachments/{node.holder}/{name}?version={node.version}&api=v2"

    def _listed(self) -> list[Node]:
        return [n for n in self.nodes.values() if not n.trashed and n.space in self.configured]

    def _changes(self, url: str) -> list[Exchange]:
        cql = parse_qs(urlsplit(url).query).get("cql", [""])[0]
        if "lastmodified" not in cql:
            return []
        found = SINCE.search(cql)
        since = None if found is None else found[1]
        floor = None
        if since is not None:
            floor = datetime.strptime(since, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
        mine = sorted(
            (n for n in self._listed() if floor is None or n.modified >= floor),
            key=lambda n: (n.modified, n.ident),
        )
        bodies = [self.body(n.ident) for n in mine]
        return search(
            changes_cql(list(self.configured), since), bodies, self.change_page, total=False
        )

    def _reads(self, node: Node) -> list[Exchange]:
        """The item reads that differ from ``FakeSite``'s: denied, trashed and large items."""
        expands = (
            (ATTACHMENT_FETCH,)
            if node.kind == "attachment"
            else (PAGE_FETCH, PAGE_READ, CONTAINER_READ)
        )
        urls = [api("content", node.ident, query=[("expand", e)]) for e in expands]
        if node.denied:
            return [status(url, 403) for url in urls]
        if node.trashed:
            return [status(url, 404) for url in urls]
        return []

    def _members(self, name: str) -> list[Exchange]:
        """A listing cut short: fifty pages of one member each, always with a next page."""
        found = []
        for start in range(50):
            body = {
                "results": [{"type": "known", "userKey": f"u-filler{start}"}],
                "start": start,
                "limit": 200,
                "size": 1,
                "_links": {"next": ELSEWHERE},
            }
            query = [("start", str(start)), ("limit", "200")]
            found.append(reply(api("group", name, "member", query=query), body))
        return found

    def exchanges(self, url: str = "") -> list[Exchange]:
        extra = self._changes(url)
        for node in self.nodes.values():
            extra += self._reads(node)
            if node.kind == "attachment":
                data = f"CONF-CANARY-8 bytes of {node.ident} v{node.version}".encode()
                data = data if node.size is None else b"x" * node.size
                target = parse_url(ORIGIN + self._link(node)).text
                extra.append(Exchange("GET", target, 200, (), data, (), 100_000))
        for name in self.cut:
            extra += self._members(name)
        rules = {
            ident: restriction(users, groups, **listing)
            for ident, (users, groups, listing) in self.restrictions.items()
        }
        site = FakeSite(
            spaces={key: space_body(key) for key in self.spaces},
            contents=[self.body(n.ident) for n in self.nodes.values() if not n.trashed],
            restrictions=rules,
            groups=self.groups,
            viewers=self.viewers,
            extra=extra,
        )
        served = site.exchanges()
        for node in self.nodes.values():
            if node.trashed:
                served += self._reads(node)
        return served


Hook = Callable[[str], Awaitable[None]]
Pairs = tuple[tuple[str, str], ...]


@dataclass
class LiveTransport(ReplayTransport):
    """Serves ``model``'s present state. ``fail`` answers a URL holding the text with that status;
    ``hook`` is awaited with each URL before it is answered. ``limit`` gives the headers of a
    429 for a URL, or None: the site is not limited."""

    model: Model = field(default_factory=Model)
    fail: dict[str, int] = field(default_factory=dict)
    hook: Hook | None = None
    limit: Callable[[str], Pairs | None] | None = None

    def __post_init__(self) -> None:
        self.exchanges = self.model.exchanges()

    async def send(self, hop: Hop) -> Replayed:
        url = hop.url.text
        if self.hook is not None:
            await self.hook(url)
        failing = [status(url, code) for text, code in self.fail.items() if text in url]
        limited = None if self.limit is None else self.limit(url)
        if limited is not None:
            body = b"<html>CONF-CANARY-429 limited</html>"
            failing.insert(0, Exchange("GET", url, 429, limited, body))
        self.exchanges = [*failing, *self.model.exchanges(url)]
        return await super().send(hop)


async def never_sleep(seconds: float) -> None:
    """The connector's sleep where no wait is short enough to be slept (M06-9)."""
    raise AssertionError("the connector slept")


def live(model: Model) -> LiveTransport:
    return LiveTransport([], model=model)


# --- the synthetic reads ------------------------------------------------------------------------

PEOPLE = ("u-ann", "u-bob", "u-cat", "u-dan", "u-eve")


@dataclass
class SiteReads:
    """A test-controlled ``PermissionReads``: space grants by key and user states."""

    clock: Callable[[], datetime]
    groups: dict[str, list[str]] = field(default_factory=dict)  # space key -> groups granted view
    users: list[str] = field(default_factory=lambda: ["u-dan"])
    active: dict[str, bool] = field(default_factory=lambda: dict.fromkeys(PEOPLE, True))
    broken: set[str] = field(default_factory=set)  # spaces whose grants read fails
    states_fail: bool = False

    def granted(self, space_key: str) -> list[str]:
        return self.groups.get(space_key, ["staff", "devs", "leads"])

    async def space_grants(self, client: Client, source: Source, space_key: str) -> SpaceGrants:
        at = self.clock()
        if space_key in self.broken:
            raise RuntimeError("synthetic space grants failure")
        users = tuple(UserGrant(u, None) for u in self.users)
        return SpaceGrants(Grants(users, tuple(self.granted(space_key)), True), False, at)

    async def user_states(self, source: Source, user_keys: Sequence[str]) -> Sequence[UserState]:
        if self.states_fail:
            raise RuntimeError("synthetic user state failure")
        at = self.clock()
        return tuple(UserState(k, self.active[k], at) for k in user_keys if k in self.active)


def people_groups() -> dict[str, list[str]]:
    return {
        "devs": ["u-ann"],
        "staff": ["u-ann", "u-bob", "u-cat", "u-eve"],
        "leads": ["u-cat"],
    }


def small_site(stamp: Callable[[], datetime] | None = None) -> Model:
    """ALPHA: a chain R(1001) - M(1002) - L(1003) with an attachment on L and on R, a blog post,
    a page X(1005) and Y(1006); BETA: a page and its attachment."""
    model = Model(groups=people_groups())
    if stamp is not None:
        model.stamp = stamp
    model.add("1001", "ALPHA")
    model.add("1002", "ALPHA", "1001")
    model.add("1003", "ALPHA", "1002")
    model.attach("att2001", "1003")
    model.attach("att2002", "1001")
    model.add("1004", "ALPHA", kind="blogpost")
    model.add("1005", "ALPHA")
    model.add("1006", "ALPHA")
    model.add("1101", "BETA")
    model.attach("att2101", "1101")
    return model


ALL_ITEMS = (
    "1001",
    "1002",
    "1003",
    "1004",
    "1005",
    "1006",
    "1101",
    "att2001",
    "att2002",
    "att2101",
)
