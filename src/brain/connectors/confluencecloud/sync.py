"""``discover`` for Confluence Cloud (M06-15 decision 5): every configured space, its current
pages, blog posts and attachments.

Discover never returns a partial listing: a configured space that is missing, archived or personal
raises a config error, and any listing that cannot be read to its end raises, so reconcile deletes
nothing. A cursor listing gives no total, so each is read twice, the second time for the ids
alone, and what only the second has is read on its own.

What remains: an entry that both readings miss is taken for deleted and comes back at the next
reconcile. It is hidden meanwhile, never shown too widely.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from brain.connectors.confluencecloud.client import Client, Query, Version
from brain.connectors.confluencecloud.config import CloudConfig
from brain.connectors.confluencecloud.errors import ConfluenceCloudConfigError
from brain.connectors.confluencecloud.items import (
    Built,
    Skip,
    as_dict,
    attachment_holder,
    attachment_item,
    content_item,
)
from brain.connectors.confluencecloud.items_policy import (
    attachments_cql,
    clean_title,
    collection_id,
    number,
    source_id,
)
from brain.connectors.confluencecloud.listing import bodies, entries_of
from brain.connectors.confluencecloud.site import check_listing_site
from brain.core.connector_api import (
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    ItemDenied,
    ItemGone,
    ItemRef,
)

SPACE_TYPES = ("global", "collaboration")
PAGE_SIZE = "250"
SEARCH_SIZE = "100"
SEARCH_EXPAND = "space,version,container,container.space"
CONTENT = {"page": "pages", "blogpost": "blogposts"}
Build = Callable[[dict[str, object]], Built | Skip | None]


@dataclass
class Tally:
    """Counts for the connector's log record (counts only)."""

    left_out: int = 0
    skipped: int = 0
    seen: set[str] = field(default_factory=set)

    def __repr__(self) -> str:
        return f"<Tally {self.left_out} {self.skipped}>"


def entry(built: Built | Skip) -> DiscoveredItem:
    if type(built) is Skip:
        ref = ItemRef(built.external_id, built.path)
        return DiscoveredItem(ref, built.collection_id, "skipped", built.reason)
    assert type(built) is Built
    ref = ItemRef(built.external_id, built.path, built.revision)
    return DiscoveredItem(ref, built.collection_id, "available")


async def read_space(
    client: Client, config: CloudConfig, key: str, *, first: bool
) -> tuple[str, str]:
    """(id, cleaned name) of the configured space ``key``: a missing, archived or personal space
    is a config error; it never gives an empty listing."""
    body = await client.get("v2", ("spaces",), (("keys", key),))
    if first:
        check_listing_site(config, body)
    results = as_dict(body).get("results")
    if type(results) is not list:
        raise client.fail("malformed")
    found = [as_dict(one) for one in results if as_dict(one).get("key") == key]
    if len(found) != 1 or found[0].get("status") != "current":
        raise ConfluenceCloudConfigError("space")
    ident = number(found[0].get("id"))
    if found[0].get("type") not in SPACE_TYPES or ident is None:
        raise ConfluenceCloudConfigError("space")
    return ident, clean_title(found[0].get("name")) or key


async def _own(client: Client, resource: str, ident: str) -> dict[str, object] | None:
    """An entry that only the second listing had, read on its own; None when it is gone. One
    that is listed and may not be read ends the call."""
    if number(ident.removeprefix("att")) is None:
        return {"id": ident}
    try:
        return as_dict(await client.get("v2", (resource, ident), item=True))
    except ItemGone:
        return None
    except ItemDenied:
        pass
    raise client.fail("status")


async def twice(
    client: Client,
    version: Version,
    parts: tuple[str, ...],
    query: Query,
    second: Query,
) -> tuple[list[dict[str, object]], list[str]]:
    """The entries of the first reading, and the ids that only the second one has."""
    listed = entries_of(client, await bodies(client, version, parts, query))
    known = {str(one["id"]) for one in listed}
    again = entries_of(client, await bodies(client, version, parts, second))
    extra = dict.fromkeys(str(one["id"]) for one in again if one["id"] not in known)
    return listed, list(extra)


class Found:
    """What one ``discover`` call has built."""

    def __init__(self) -> None:
        self.tally = Tally()
        self.items: list[DiscoveredItem] = []

    def add(self, built: Built | Skip | None) -> Built | None:
        if built is None:
            self.tally.left_out += 1
            return None
        if built.external_id in self.tally.seen:
            return None
        self.tally.seen.add(built.external_id)
        self.tally.skipped += type(built) is Skip
        self.items.append(entry(built))
        return built if type(built) is Built else None


async def _content(
    client: Client, found: Found, key: str, space: str, kind: str, holders: dict[str, str]
) -> None:
    query = (("status", "current"), ("limit", PAGE_SIZE))
    parts = ("spaces", space, CONTENT[kind])
    listed, extra = await twice(client, "v2", parts, query, query)
    for ident in extra:
        body = await _own(client, CONTENT[kind], ident)
        if body is not None:
            listed.append(body)
    for body in listed:
        built = found.add(content_item(kind, body, key, space))
        if built is not None:
            ident_of = source_id(built.external_id)
            assert ident_of is not None
            holders[ident_of[1]] = built.title


async def _attachments(client: Client, found: Found, key: str, holders: dict[str, str]) -> None:
    query = (("cql", attachments_cql(key)), ("limit", SEARCH_SIZE))
    expanded = (*query, ("expand", SEARCH_EXPAND))
    listed, extra = await twice(client, "v1", ("content", "search"), expanded, query)
    for body in listed:
        if as_dict(body.get("space")).get("key") != key:
            found.tally.left_out += 1
            continue
        holder = number(as_dict(body.get("container")).get("id"))
        found.add(attachment_item(body, key, holder, holders))
    for ident in extra:
        own = await _own(client, "attachments", ident)
        if own is None:
            continue
        named = attachment_holder(own)
        found.add(attachment_item(own, key, None if named is None else named[1], holders))


async def discover(client: Client, config: CloudConfig) -> tuple[Discovery, Tally]:
    found = Found()
    collections: list[DiscoveredCollection] = []
    for position, key in enumerate(config.spaces):
        space, name = await read_space(client, config, key, first=position == 0)
        collections.append(DiscoveredCollection(collection_id(key), name))
        holders: dict[str, str] = {}
        for kind in CONTENT:
            await _content(client, found, key, space, kind, holders)
        await _attachments(client, found, key, holders)
    return Discovery(collections, found.items), found.tally
