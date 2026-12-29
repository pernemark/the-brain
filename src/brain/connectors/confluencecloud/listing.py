"""Complete Confluence Cloud listings (M06-15 decisions 4 and 5).

Every list is read to its end by its cursor, or the call raises: a partial listing would make
reconcile delete live items. A listing stops at 100,000 entries or 10,000 requests and raises past
either.
"""

from __future__ import annotations

from brain.connectors.confluencecloud.client import Client, Query, Version
from brain.connectors.confluencecloud.cursor_paging import (
    MAX_ENTRIES,
    MAX_REQUESTS,
    PageRefused,
    cursor_page,
)


async def bodies(
    client: Client,
    version: Version,
    parts: tuple[str, ...],
    query: Query,
    *,
    item: bool = False,
) -> list[object]:
    """The body of every page of one list, in order."""
    found: list[object] = []
    seen: set[str] = set()
    cursor: str | None = None
    entries = 0
    for _ in range(MAX_REQUESTS):
        asked = query if cursor is None else (*query, ("cursor", cursor))
        body = await client.get(version, parts, asked, item=item)
        refused = False
        try:
            page = cursor_page(body, seen)
        except PageRefused:
            refused = True
        if refused:
            raise client.fail("malformed")
        found.append(body)
        entries += len(page.entries)
        if entries > MAX_ENTRIES:
            break
        cursor = page.cursor
        if cursor is None:
            return found
    raise client.fail("listing")


def entries_of(client: Client, found: list[object]) -> list[dict[str, object]]:
    """The objects of the pages :func:`bodies` accepted; a result that is not an object with a
    text ``id`` is a malformed page."""
    listed: list[dict[str, object]] = []
    for body in found:
        assert type(body) is dict
        for entry in body["results"]:
            if type(entry) is not dict or type(entry.get("id")) is not str:
                raise client.fail("malformed")
            listed.append(entry)
    return listed
