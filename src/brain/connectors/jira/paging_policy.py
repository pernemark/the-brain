"""Offset paging checks for Jira listings (M06-6 decision 6). Pure: no I/O.

A page answers a request built by the connector with ``startAt`` and ``maxResults``; no ``self``,
``next`` or ``nextPage`` link of a response is ever read. A page is accepted only when:

- ``startAt`` is an integer equal to the one asked;
- the entries are a list;
- ``total``, where given, is an integer not below ``startAt`` + the page's count;
- ``isLast``, where given, is a boolean;
- at least one of ``total`` and ``isLast`` is given;
- ``isLast`` true never comes with a ``total`` above ``startAt`` + the count;
- a page that is not last holds at least one entry.

The page is last when ``isLast`` is true or ``startAt`` + count equals ``total``. The next
``startAt`` is the previous one plus the number of entries returned, never plus ``maxResults``.
Anything else raises :class:`PageRefused` with fixed text.

:func:`shrunk` reads one of these refusals, and one empty last page, as a sign of its own: the
listing holds no more entries than the offset asked (M06-25).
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


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def shrunk(body: object, asked: int, key: str) -> bool:
    """Whether ``body``, asked at an offset above 0, says that the listing holds no more entries
    than that offset: ``startAt`` as asked, an empty list, an integer ``total`` from 0 up to and
    including it, and no ``isLast`` other than true (M06-25 decision 1)."""
    if asked <= 0 or type(body) is not dict:
        return False
    start, total = body.get("startAt"), body.get("total")
    return (
        type(start) is int
        and start == asked
        and body.get(key) == []
        and type(total) is int
        and 0 <= total <= asked
        and body.get("isLast", True) is True
    )


def offset_page(body: object, asked: int, key: str) -> Page:
    """The checked page of ``body`` for the offset ``asked``; entries under ``key``."""
    if type(body) is not dict:
        raise PageRefused("a page is not an object")
    if body.get("startAt") != asked or type(body.get("startAt")) is not int:
        raise PageRefused("a page starts at another offset than the one asked")
    entries = body.get(key)
    if type(entries) is not list:
        raise PageRefused("a page has no list of entries")
    count = len(entries)
    reached = asked + count
    total = body.get("total") if "total" in body else None
    if "total" in body and (not _count(total) or total is None or total < reached):
        raise PageRefused("a page total is below the entries read")
    if "isLast" in body and type(body["isLast"]) is not bool:
        raise PageRefused("a page isLast is not a boolean")
    is_last = body.get("isLast")
    if "total" not in body and "isLast" not in body:
        raise PageRefused("a page has neither total nor isLast")
    if is_last is True and total is not None and total > reached:
        raise PageRefused("a last page has a larger total")
    last = is_last is True or (total is not None and reached == total)
    if not last and count == 0:
        raise PageRefused("a page that is not last is empty")
    return Page(tuple(entries), total, last, reached)
