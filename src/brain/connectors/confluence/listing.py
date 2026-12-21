"""Complete Confluence listings: configured spaces and a space's content of one type.

M06-2 decisions 6 and 7.

Every listing is paged by offset (:mod:`paging_policy`) and read to its end, or it raises: a
partial listing would make reconcile delete live items. ``discover``'s content listings follow
the count rules:

- every page carries ``totalSize`` as an integer, else the listing raises;
- a ``totalSize`` that grows between pages is accepted (new content sorts at the end);
- a ``totalSize`` that falls restarts the listing from ``start`` 0;
- at the end, the number of distinct raw ``id`` values (the JSON text of the ``id`` field) of every
  result read, taken before any per-result check or skip, must equal the last ``totalSize``, else
  the listing restarts; a result with no ``id`` is a malformed page;
- a listing gets one restart in total, whichever rule triggers it; the next trigger raises.

A listing stops at 100,000 entries or 10,000 requests and raises past either. The public CQL
documentation states no cap on how far a search pages, so none is applied beyond these.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from brain.connectors.confluence.client import Client, Query
from brain.connectors.confluence.errors import ConfluenceConfigError, ConfluenceError
from brain.connectors.confluence.items_policy import clean_title, discover_cql
from brain.connectors.confluence.paging_policy import (
    MAX_ENTRIES,
    MAX_REQUESTS,
    Page,
    PageRefused,
    offset_page,
)

SEARCH_PAGE = 100
EXPAND = "space,version,container,container.space"
SEARCH = ("content", "search")


class Restart(Exception):
    """A count rule asks for the listing to be read again from ``start`` 0, after ``requests``."""

    def __init__(self, requests: int) -> None:
        super().__init__()
        self.requests = requests


async def read_space(client: Client, key: str) -> str:
    """The cleaned name of the configured space ``key`` (the key when it has none): a missing,
    archived or personal space is a config error; it never gives an empty listing."""
    body = await client.get(("space", key), space=True)
    if type(body) is not dict or body.get("key") != key:
        raise ConfluenceConfigError("space")
    if body.get("status") != "current" or body.get("type") != "global":
        raise ConfluenceConfigError("space")
    return clean_title(body.get("name")) or key


async def page(
    client: Client, cql: str, start: int, *, need_total: bool, size: int = SEARCH_PAGE
) -> Page:
    """One checked content search page of ``cql`` at ``start``."""
    query: Query = (
        ("cql", cql),
        ("expand", EXPAND),
        ("start", str(start)),
        ("limit", str(size)),
    )
    body = await client.get(SEARCH, query)
    refused = False
    try:
        return offset_page(body, start, need_total=need_total)
    except PageRefused:
        refused = True
    assert refused
    raise client.fail("malformed") from None


def raw_id(result: object) -> str:
    """The JSON text of a result's ``id``; a result without one is a malformed page."""
    if type(result) is not dict or "id" not in result:
        raise PageRefused("a result has no id")
    return json.dumps(result["id"], sort_keys=True)


@dataclass(repr=False)
class Counted:
    """One pass of a counted listing."""

    results: list[object]
    seen: set[str]
    total: int | None = None
    requests: int = 0

    def __repr__(self) -> str:
        return f"<Counted {len(self.results)} results>"


def _count(counted: Counted, current: Page) -> None:
    assert current.total is not None
    if counted.total is not None and current.total < counted.total:
        raise Restart(counted.requests)
    counted.total = current.total
    for result in current.entries:
        counted.seen.add(raw_id(result))
        counted.results.append(result)


async def _pass(client: Client, cql: str, spent: int) -> list[object]:
    """One pass; ``spent`` requests of the listing's budget went to an earlier pass."""
    counted = Counted([], set(), requests=spent)
    start = 0
    while True:
        counted.requests += 1
        if counted.requests > MAX_REQUESTS:
            raise ConfluenceError("listing")
        current = await page(client, cql, start, need_total=True)
        _count(counted, current)
        if len(counted.results) > MAX_ENTRIES:
            raise ConfluenceError("listing")
        if current.last:
            break
        start = current.next_start
    if len(counted.seen) != counted.total:
        raise Restart(counted.requests)
    return counted.results


async def content(client: Client, space_key: str, kind: str) -> list[object]:
    """Every search result of ``kind`` in the space, under the count rules (duplicates kept)."""
    cql = discover_cql(space_key, kind)
    restarted = False
    spent = 0  # the request budget covers the whole listing, the restart included
    while True:
        malformed = False
        try:
            return await _pass(client, cql, spent)
        except Restart as again:
            if restarted:
                raise ConfluenceError("listing") from None
            restarted = True
            spent = again.requests
        except PageRefused:
            malformed = True
        if malformed:
            raise ConfluenceError("malformed") from None
