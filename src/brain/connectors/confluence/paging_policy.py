"""Offset paging checks for Confluence listings (M06-2 decision 6). Pure: no I/O.

A page answers a request built by the connector with ``start`` and ``limit``; the response's
``_links.next`` is read only as a flag (is there more?), never requested. A page is accepted only
when:

- it is an object whose ``results`` is a list;
- ``size`` is an integer equal to the number of results;
- ``start`` is an integer equal to the one asked;
- ``_links``, where given, is an object;
- ``totalSize``, where the listing needs it, is an integer ≥ 0 (its changes are the listing's
  count rules, not a page check);
- a page that is not last (it has a ``next`` link) holds at least one result.

The page is last when it has no ``next`` link. The next ``start`` is the previous one plus the
number of results returned, never plus ``limit``. Anything else raises :class:`PageRefused` with
fixed text.
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_ENTRIES = 100_000
MAX_REQUESTS = 10_000


class PageRefused(ValueError):
    """A page is not consistent with the request or with itself (fixed text)."""


@dataclass(frozen=True, repr=False)
class Page:
    entries: tuple[object, ...]
    total: int | None
    last: bool
    next_start: int

    def __repr__(self) -> str:
        return f"<Page {len(self.entries)} entries>"


def offset_page(body: object, asked: int, *, need_total: bool = False) -> Page:
    """The checked page of ``body`` for the offset ``asked``."""
    if type(body) is not dict:
        raise PageRefused("a page is not an object")
    entries = body.get("results")
    if type(entries) is not list:
        raise PageRefused("a page has no list of results")
    count = len(entries)
    size = body.get("size")
    if type(size) is not int or size != count:
        raise PageRefused("a page size differs from its result count")
    start = body.get("start")
    if type(start) is not int or start != asked:
        raise PageRefused("a page starts at another offset than the one asked")
    links = body.get("_links", {})
    if type(links) is not dict:
        raise PageRefused("a page has malformed links")
    reached = asked + count
    total: int | None = None
    if need_total:
        given = body.get("totalSize")
        if type(given) is not int or given < 0:
            raise PageRefused("a page has no usable totalSize")
        total = given
    last = "next" not in links
    if not last and count == 0:
        raise PageRefused("a page that is not last is empty")
    return Page(tuple(entries), total, last, reached)
