"""``discover`` for Confluence (M06-2 decision 7): every configured space, its current pages, blog
posts and attachments.

Discover never returns a partial listing: a configured space that is missing, archived or
personal raises a config error, and any listing that cannot be read to its end raises
(:mod:`listing`), so reconcile deletes nothing. Each content type is listed through CQL content
search, one listing per space and type, in ascending creation order. A result of another space or
type, one that is not ``current``, or an attachment whose container is not a ``current`` page or
blog post of the space, is left out and counted; a result with a malformed id, version, container
id or download link is ``skipped`` with a reason code. Each external id is listed once.

What remains (stated in the work file): a deletion and an addition between the same two pages
leave the count unchanged, so an entry skipped by the shift is not caught; that reconcile deletes
it and the next reconcile brings it back.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from brain.connectors.confluence.client import Client
from brain.connectors.confluence.config import ConfluenceConfig
from brain.connectors.confluence.items import Built, Skip, build
from brain.connectors.confluence.items_policy import TYPES, collection_id
from brain.connectors.confluence.listing import content, read_space
from brain.core.connector_api import DiscoveredCollection, DiscoveredItem, Discovery, ItemRef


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


async def discover(client: Client, config: ConfluenceConfig) -> tuple[Discovery, Tally]:
    tally = Tally()
    collections: list[DiscoveredCollection] = []
    found: list[DiscoveredItem] = []
    for key in config.spaces:
        name = await read_space(client, key)
        collections.append(DiscoveredCollection(collection_id(key), name))
        for kind in TYPES:
            for result in await content(client, key, kind):
                built = build(result, (key,), (kind,), config.context)
                if built is None:
                    tally.left_out += 1
                    continue
                if built.external_id in tally.seen:
                    continue
                tally.seen.add(built.external_id)
                tally.skipped += type(built) is Skip
                found.append(entry(built))
    return Discovery(collections, found), tally
