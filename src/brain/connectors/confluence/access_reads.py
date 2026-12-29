"""``permissions()`` for Confluence (M06-2 decision 11): read, build one ``AccessInput``, map it.

Reads, each with the platform clock read before it; nothing outlives the call:

1. the item (``ancestors`` for a page or blog post, the container for an attachment, then the
   container with its ``ancestors``). Its space must be a configured space (moved out:
   ``PermissionUnknown``). A page response with no ``ancestors`` key raises; ``[]`` is a root page.
   Ancestors are root first; an ancestor entry that names a space other than the item's raises
   (a Confluence page tree does not cross spaces, so an entry without one is taken as the item's);
2. each node's view restriction (ancestors root first, the container, the item) in the
   ``byOperation`` shape, the first page only: a ``read`` user or group listing whose ``start`` is
   not exactly ``0`` raises before the parser runs, and no later page is ever requested. A node's
   read time is that of the read that gave its status (the earlier one);
3. the space (status) and ``PermissionReads.space_grants`` (:mod:`space_reads`); the site
   anonymous setting is unknown (decision 3), so nothing is ever ``public``;
4. memberships and user states (:mod:`member_reads`).

``RateLimited`` passes from every read, those of ``PermissionReads`` included (M06-9). ``ItemGone``
and ``ItemDenied`` come only from the read of the item itself; every other failure is
``PermissionUnknown`` (the client, and :func:`member_reads.guarded` for ``PermissionReads``).
:func:`build_input` is the connector's only builder of an
``AccessInput``: the same ``UserState`` values go to ``with_user_states`` and to
``AccessInput.user_states``, and ``ancestors`` is always given.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from brain.connectors.confluence.access_check import MAX_ANCESTORS
from brain.connectors.confluence.access_model import (
    AccessInput,
    Grants,
    Membership,
    Node,
    NoRestriction,
    SiteAnonymous,
    Space,
    UserState,
    unknown,
)
from brain.connectors.confluence.access_policy import AccessResult, map_access
from brain.connectors.confluence.client import Client
from brain.connectors.confluence.config import ConfluenceConfig
from brain.connectors.confluence.items import as_dict, space_key
from brain.connectors.confluence.items_policy import CONTAINER_TYPES, attachment_id, content_id
from brain.connectors.confluence.member_reads import (
    guarded,
    levels,
    memberships,
    states,
    user_keys,
)
from brain.connectors.confluence.restriction_policy import parse_restrictions, with_user_states
from brain.core.connector_api import Source

Clock = Callable[[], datetime]
BUDGET = 4_210  # M06-19: 200 groups, the listing and the anonymous read, and room
RESTRICTION_EXPAND = "read.restrictions.user,read.restrictions.group"
NodeRead = tuple[str, str, str, datetime]  # id, type, status, read time


@dataclass(frozen=True, repr=False)
class SpaceGrants:
    """A space's view grants (folded groups), its anonymous flag, and the platform time taken
    before they were read."""

    grants: Grants
    anonymous: bool
    read_at: datetime

    def __repr__(self) -> str:
        return "<SpaceGrants>"


class UserStateReads(Protocol):
    def user_states(
        self, source: Source, user_keys: Sequence[str]
    ) -> Awaitable[Sequence[UserState]]: ...


class PermissionReads(UserStateReads, Protocol):
    """The view grants of a space and the states of users (decision 2, M06-19). ``client`` is the
    call's own, for its requests and budget.

    An implementation that meets a limit of the source as a whole raises the contract's
    ``RateLimited`` (M06-9 decision 3), never an empty or shorter answer; anything else it raises is
    ``PermissionUnknown``."""

    def space_grants(
        self, client: Client, source: Source, space_key: str
    ) -> Awaitable[SpaceGrants]: ...


@dataclass(repr=False)
class Chain:
    """What one call has read of the item's chain; it outlives nothing but the call."""

    space_key: str
    content: NodeRead
    container: NodeRead | None = None
    ancestors: list[NodeRead] = field(default_factory=list)

    def __repr__(self) -> str:
        return f"<Chain {len(self.ancestors)} ancestors>"

    def nodes(self) -> list[NodeRead]:
        tail = [n for n in (self.container, self.content) if n is not None]
        return [*self.ancestors, *tail]


def build_input(
    instance: str,
    space: Space,
    site: SiteAnonymous,
    nodes: Sequence[Node],
    has_container: bool,
    listings: Sequence[Membership],
    user_states: Sequence[UserState],
) -> AccessInput:
    """The one ``AccessInput`` of a call (root first ``nodes``, then container, then item)."""
    given = tuple(user_states)

    def stated(node: Node) -> Node:
        restriction = node.restriction
        if type(restriction) is Grants:
            restriction = with_user_states(restriction, given)
        return Node(node.id, node.type, node.status, node.space_key, restriction, node.read_at)

    checked = [stated(node) for node in nodes]
    split = len(checked) - (2 if has_container else 1)
    space_grants = with_user_states(space.grants, given)
    assert type(space_grants) is Grants
    return AccessInput(
        instance,
        Space(space.key, space.status, space_grants, space.anonymous, space.read_at),
        site,
        checked[-1],
        checked[-2] if has_container else None,
        ancestors=tuple(checked[:split]),
        memberships=tuple(listings),
        user_states=given,
    )


def _node(body: dict[str, object], kind: str, at: datetime) -> NodeRead:
    ident = body.get("id")
    found = attachment_id(ident) if kind == "attachment" else content_id(ident)
    status = body.get("status")
    if found is None or body.get("type") != kind or type(status) is not str:
        raise unknown("a Confluence content read is not in the documented shape")
    return found, kind, status, at


def _ancestors(body: dict[str, object], kind: str, key: str, at: datetime) -> list[NodeRead]:
    if "ancestors" not in body:
        if kind == "page":
            raise unknown("a Confluence page read has no ancestors")
        return []
    listed = body["ancestors"]
    if type(listed) is not list:
        raise unknown("Confluence ancestors are not a list")
    if len(listed) > MAX_ANCESTORS:
        raise unknown("the page tree has more than 1000 ancestors")
    entries = [as_dict(entry) for entry in listed]
    if any("space" in entry and space_key(entry) != key for entry in entries):
        raise unknown("a Confluence ancestor is in another space")
    return [_node(entry, "page", at) for entry in entries]


async def _read(client: Client, ident: str, expand: str, item: bool) -> dict[str, object]:
    body = await client.get(("content", ident), (("expand", expand),), item=item)
    if type(body) is not dict:
        raise unknown("a Confluence content read is not an object")
    return body


async def _chain(client: Client, config: ConfluenceConfig, ident: str, clock: Clock) -> Chain:
    at = clock()
    if attachment_id(ident) is not None:
        body = await _read(client, ident, "version,space,container,container.space", True)
        kind = "attachment"
    else:
        body = await _read(client, ident, "space,version,ancestors", True)
        given = body.get("type")
        if given not in CONTAINER_TYPES:
            raise unknown("a Confluence content read has an unexpected type")
        kind = str(given)
    key = space_key(body)
    if key is None or key not in config.spaces:
        raise unknown("the Confluence item is not in a configured space")
    content = _node(body, kind, at)
    if content[0] != ident:
        raise unknown("the Confluence content read is not the item asked")
    chain = Chain(key, content)
    holder = body
    if kind == "attachment":
        container_id = content_id(as_dict(body.get("container")).get("id"))
        if container_id is None:
            raise unknown("a Confluence attachment has no container")
        at = clock()
        holder = await _read(client, container_id, "space,ancestors", False)
        holder_kind = holder.get("type")
        if holder_kind not in CONTAINER_TYPES or space_key(holder) != key:
            raise unknown("a Confluence attachment container is not a page or blog post")
        assert type(holder_kind) is str
        chain.container = _node(holder, holder_kind, at)
        if chain.container[0] != container_id:
            raise unknown("the Confluence container read is not the container asked")
    chain.ancestors = _ancestors(holder, str(holder.get("type")), key, at)
    return chain


def _first_pages_only(body: object) -> None:
    restrictions = as_dict(as_dict(as_dict(body).get("read")).get("restrictions"))
    for which in ("user", "group"):
        start = as_dict(restrictions.get(which)).get("start")
        if type(start) is not int or start != 0:
            raise unknown("a Confluence restriction listing is not its first page")


async def _restriction(client: Client, ident: str) -> Grants | NoRestriction:
    parts = ("content", ident, "restriction", "byOperation")
    body = await client.get(parts, (("expand", RESTRICTION_EXPAND),))
    _first_pages_only(body)
    return parse_restrictions(body)


async def _space(
    client: Client, reads: PermissionReads, source: Source, key: str, clock: Clock
) -> Space:
    at = clock()
    body = as_dict(await client.get(("space", key)))
    status = body.get("status")
    if body.get("key") != key or type(status) is not str:
        raise unknown("a Confluence space read is not in the documented shape")
    granted = await guarded(reads.space_grants(client, source, key))
    if type(granted) is not SpaceGrants or type(granted.grants) is not Grants:
        raise unknown("the Confluence space grants have the wrong type")
    read_at = min(at, granted.read_at)
    return Space(key, status, granted.grants, granted.anonymous, read_at)


async def permissions(
    client: Client,
    config: ConfluenceConfig,
    reads: PermissionReads,
    source: Source,
    external_id: str,
    clock: Clock,
) -> AccessResult:
    if content_id(external_id) is None and attachment_id(external_id) is None:
        raise unknown("the Confluence item reference is not one of this connector's")
    chain = await _chain(client, config, external_id, clock)
    nodes = []
    restrictions = []
    for ident, kind, status, at in chain.nodes():
        restriction = await _restriction(client, ident)
        restrictions.append(restriction)
        nodes.append(Node(ident, kind, status, chain.space_key, restriction, at))
    space = await _space(client, reads, source, chain.space_key, clock)
    site = SiteAnonymous(None, clock())
    listed = levels(space.grants, restrictions)
    found = await memberships(client, listed, clock)
    given = await states(reads, source, user_keys(listed, found))
    built = build_input(
        config.instance, space, site, nodes, chain.container is not None, found, given
    )
    return map_access(built)
