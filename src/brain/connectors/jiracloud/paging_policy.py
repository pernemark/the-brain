"""Paging checks for Jira Cloud listings (M06-6 decision 6, M06-12 decisions 6 and 7). Pure.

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
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_ENTRIES = 100_000
MAX_REQUESTS = 10_000
MAX_TOKEN_BYTES = 2048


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


def token_page(body: object) -> tuple[list[dict[str, object]], str | None]:
    """The issues and next token (None on the last page) of a ``/search/jql`` page.

    Accepted only when the issues are a list of objects, ``isLast`` is a boolean, a page that is
    not last has a non-empty ``nextPageToken`` of at most :data:`MAX_TOKEN_BYTES`, the last one
    has none, and no warning is given.
    """
    if type(body) is not dict:
        raise PageRefused("a page is not an object")
    if body.get("warnings", []) != []:
        raise PageRefused("a page has warnings")
    issues, last, token = body.get("issues"), body.get("isLast"), body.get("nextPageToken")
    if type(issues) is not list or any(type(issue) is not dict for issue in issues):
        raise PageRefused("a page has no list of issues")
    if type(last) is not bool:
        raise PageRefused("a page does not say whether it is the last")
    if last:
        if token is not None:
            raise PageRefused("a last page has a next token")
        return issues, None
    if type(token) is not str or not token or not fits(token):
        raise PageRefused("a page that is not last has no usable token")
    return issues, token


def fits(token: str) -> bool:
    return len(token.encode("utf-8", "surrogatepass")) <= MAX_TOKEN_BYTES
