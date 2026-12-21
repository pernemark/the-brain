"""Links, title and robots directives of an HTML page (pure; criterion 7 of M04-4).

HTML is untrusted input and is read for these facts only (D11). ``parse_page(content, charset,
token)`` reads at most ``MAX_HTML_BYTES`` of the body, decodes it with the response charset when
that is UTF-8, ASCII, Latin-1 or cp1252 (after ``codecs.lookup``) and as UTF-8 otherwise, always
with ``errors="replace"``, and feeds it once to a standard-library ``html.parser.HTMLParser`` with
``convert_charrefs=True``. That parser scans with bounded steps per character (no regular
expression with nested quantifiers here), so work is linear in the input; a timing test holds it.
Its tag scanner keeps state per attribute, so a tag is scanned within a window of at most
``MAX_TAG_CHARS`` characters: a tag longer than that is skipped up to its next ``>`` and counted
as ``links_truncated``. Memory per page is therefore bounded too. The skip ends at the first
``>`` past the window, even one inside a quoted attribute, so the facts read after a skipped tag
are best-effort: markup in the rest of that attribute may be read as tags. They never widen
access: a link read there is only a candidate that the crawl still puts through scope, robots.txt
and the guarded fetch, and a ``noindex`` or ``nofollow`` read there can only keep content out.

It collects the raw ``href`` of every ``<a>`` and ``<area>`` in document order (at most
``MAX_LINKS_PER_PAGE``), the first ``<base href>``, the text of the first ``<title>`` (at most
``MAX_TITLE_CHARS`` characters) and the directives of every ``<meta name="robots">`` or
``<meta name="<token>">`` (name compared case-insensitively, content split on ``,``, trimmed and
lower-cased). ``noindex`` and ``none`` mean no index, ``nofollow`` and ``none`` mean no links
followed (decision 11). Nothing here resolves a link, decides scope or keeps page text other than
the raw hrefs, the base and the title.
"""

from __future__ import annotations

import codecs
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser

from brain.core import connector_api

MAX_HTML_BYTES = 4 * 1024 * 1024
MAX_LINKS_PER_PAGE = 5000
MAX_TITLE_CHARS = 4 * connector_api.MAX_TITLE_BYTES
MAX_TAG_CHARS = 16 * 1024
_CHARSETS = frozenset(codecs.lookup(name).name for name in ("utf-8", "ascii", "latin-1", "cp1252"))
_LINK_TAGS = frozenset({"a", "area"})
_TRIM = " \t\n\r\x0c"


@dataclass(frozen=True)
class PageFacts:
    """What the crawler reads from one page (exact types)."""

    links: tuple[str, ...]
    base: str | None
    title: str | None
    noindex: bool
    nofollow: bool
    links_truncated: bool

    def __post_init__(self) -> None:
        ok = (
            type(self.links) is tuple
            and all(type(link) is str for link in self.links)
            and (self.base is None or type(self.base) is str)
            and (self.title is None or type(self.title) is str)
            and all(type(flag) is bool for flag in (self.noindex, self.nofollow))
            and type(self.links_truncated) is bool
        )
        if not ok:
            raise connector_api.InvalidValue("not page facts")


def directive_flags(directives: list[str]) -> tuple[bool, bool]:
    """``(noindex, nofollow)`` of lower-cased, trimmed robots directives."""
    none = "none" in directives
    return none or "noindex" in directives, none or "nofollow" in directives


def _decoder(charset: str | None) -> str:
    if type(charset) is not str:
        return "utf-8"
    try:
        name = codecs.lookup(charset).name
    except LookupError:
        return "utf-8"
    return name if name in _CHARSETS else "utf-8"


def _attribute(attrs: list[tuple[str, str | None]], name: str) -> str | None:
    for key, value in attrs:
        if key == name:
            return value
    return None


class _Collector(HTMLParser):
    def __init__(self, token: str) -> None:
        super().__init__(convert_charrefs=True)
        self.token = token
        self.links: list[str] = []
        self.truncated = False
        self.base: str | None = None
        self.title_parts: list[str] = []
        self.title_size = 0
        self.title_state = 0  # 0: before the first <title>, 1: inside it, 2: after it
        self.directives: list[str] = []

    def parse_starttag(self, i: int) -> int:
        return self._windowed(i, super().parse_starttag)

    def parse_endtag(self, i: int) -> int:
        return self._windowed(i, super().parse_endtag)

    def _windowed(self, i: int, parse: Callable[[int], int]) -> int:
        """Parse the tag at ``i`` within ``MAX_TAG_CHARS`` characters; skip a longer one."""
        rawdata = self.rawdata
        if len(rawdata) - i <= MAX_TAG_CHARS:
            return parse(i)
        self.rawdata = rawdata[i : i + MAX_TAG_CHARS]
        try:
            end = parse(0)
        finally:
            self.rawdata = rawdata
        if end >= 0:
            return i + end
        self.truncated = True
        close = rawdata.find(">", i + MAX_TAG_CHARS)
        return len(rawdata) if close < 0 else close + 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _LINK_TAGS:
            href = _attribute(attrs, "href")
            if href is not None:
                if len(self.links) < MAX_LINKS_PER_PAGE:
                    self.links.append(href)
                else:
                    self.truncated = True
        elif tag == "base" and self.base is None:
            self.base = _attribute(attrs, "href")
        elif tag == "title" and self.title_state == 0:
            self.title_state = 1
        elif tag == "meta":
            self._meta(attrs)

    def _meta(self, attrs: list[tuple[str, str | None]]) -> None:
        name = (_attribute(attrs, "name") or "").strip(_TRIM).lower()
        if name not in ("robots", self.token) or name == "":
            return
        content = _attribute(attrs, "content") or ""
        self.directives.extend(part.strip(_TRIM).lower() for part in content.split(","))

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self.title_state == 1:
            self.title_state = 2

    def handle_data(self, data: str) -> None:
        if self.title_state == 1 and self.title_size < MAX_TITLE_CHARS:
            piece = data[: MAX_TITLE_CHARS - self.title_size]
            self.title_parts.append(piece)
            self.title_size += len(piece)


def parse_page(content: bytes, charset: str | None, token: str) -> PageFacts:
    """The facts of one HTML body (see the module docstring)."""
    if type(content) is not bytes or type(token) is not str:
        raise connector_api.InvalidValue("content must be bytes and token a string")
    cut = len(content) > MAX_HTML_BYTES
    text = content[:MAX_HTML_BYTES].decode(_decoder(charset), errors="replace")
    collector = _Collector(token.lower())
    collector.feed(text)
    collector.close()
    noindex, nofollow = directive_flags(collector.directives)
    title = "".join(collector.title_parts) if collector.title_state else None
    return PageFacts(
        tuple(collector.links),
        collector.base,
        title,
        noindex,
        nofollow,
        collector.truncated or cut,
    )
