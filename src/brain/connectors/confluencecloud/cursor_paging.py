"""Cursor paging checks of Confluence Cloud lists (M06-15 decision 4). Pure: no I/O.

Version 2 of the API, and the content search of version 1, give the next page as
``_links.next``. Only the value of its ``cursor`` is taken, at most 2,048 bytes; the connector
builds the address anew and never follows a link. A page is accepted only when it is an object
with a list of ``results``, ``_links`` is an object where given, a page that has a next one holds
at least one result, and its cursor was not seen before. Anything else raises
:class:`PageRefused` with fixed text.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

MAX_CURSOR_BYTES = 2048
MAX_ENTRIES = 100_000
MAX_REQUESTS = 10_000


class PageRefused(ValueError):
    """A page is not consistent with the request or with itself (fixed text)."""


@dataclass(frozen=True, repr=False)
class CursorPage:
    entries: tuple[object, ...]
    cursor: str | None

    def __repr__(self) -> str:
        return f"<CursorPage {len(self.entries)} entries>"


def _cursor(link: object) -> str:
    if type(link) is not str:
        raise PageRefused("a next link is not text")
    try:
        query = urlsplit(link).query
    except ValueError:
        raise PageRefused("a next link cannot be parsed") from None
    found = [part.partition("=")[2] for part in query.split("&") if part.startswith("cursor=")]
    if len(found) != 1:
        raise PageRefused("a next link has no single cursor")
    try:
        cursor = unquote(found[0], errors="strict")
        size = len(cursor.encode("utf-8"))
    except UnicodeError:
        raise PageRefused("a cursor is not text") from None
    if not 0 < size <= MAX_CURSOR_BYTES:
        raise PageRefused("a cursor is empty or too long")
    return cursor


def cursor_page(body: object, seen: set[str]) -> CursorPage:
    """The checked page of ``body``; its cursor is added to ``seen``."""
    if type(body) is not dict:
        raise PageRefused("a page is not an object")
    entries = body.get("results")
    if type(entries) is not list:
        raise PageRefused("a page has no list of results")
    links = body.get("_links", {})
    if type(links) is not dict:
        raise PageRefused("a page has malformed links")
    if "next" not in links:
        return CursorPage(tuple(entries), None)
    if not entries:
        raise PageRefused("a page that is not last is empty")
    cursor = _cursor(links["next"])
    if cursor in seen:
        raise PageRefused("a cursor came twice")
    seen.add(cursor)
    return CursorPage(tuple(entries), cursor)
