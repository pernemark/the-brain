"""Sitemaps: XML, text and gzip parsing with fixed bounds (pure; criterion 6 of M04-3).

``parse(content, media_type, max_bytes)`` gives a ``Sitemap`` (``urlset`` or ``index`` and its
locations as text, at most ``MAX_SITEMAP_ENTRIES``) or a ``SitemapError`` with one reason:

- ``sitemap_too_large``: more than ``max_bytes`` of output after decompression (gzip is read with
  ``zlib.decompressobj(...).decompress(data, max_bytes + 1)``, so the output never exceeds one
  byte past the limit in memory, whatever the compressed size);
- ``sitemap_invalid``: anything else that is not a well-formed sitemap, including a DTD, an entity
  declaration, a corrupt, truncated or multi-member gzip stream, or a ``loc`` past
  ``connector_api.MAX_URL_BYTES``.

XML goes through ``defusedxml.ElementTree.XMLParser`` with ``forbid_dtd``, ``forbid_entities`` and
``forbid_external`` set, into a target that keeps only the text of ``loc`` elements directly under
``url`` (in a ``urlset``) or ``sitemap`` (in a ``sitemapindex``); no tree is built. Locations are
text: the caller normalises them. ``lastmod``, ``changefreq`` and ``priority`` are never read.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass

from defusedxml import ElementTree

from brain.core import connector_api

MAX_SITEMAP_ENTRIES = 50_000
SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
INVALID = "sitemap_invalid"
TOO_LARGE = "sitemap_too_large"
_WHITESPACE = b" \t\n\r\x0c"
_TEXT_WHITESPACE = " \t\n\r\x0c"
_XML_TYPES = ("application/xml", "text/xml")
_MAX_DEPTH = 64
_CHUNK = 64 * 1024
_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class Sitemap:
    kind: str
    locations: tuple[str, ...]
    truncated: bool = False


@dataclass(frozen=True)
class SitemapError:
    reason: str

    def __post_init__(self) -> None:
        if self.reason not in (INVALID, TOO_LARGE):
            raise connector_api.InvalidValue("not a sitemap error reason")


class _Stop(Exception):
    """Internal: stop reading (the entry bound was reached)."""


class _Bad(Exception):
    """Internal: the document is not a sitemap."""


class _Target:
    """Collects ``loc`` texts; keeps no tree."""

    def __init__(self) -> None:
        self.kind = ""
        self.locations: list[str] = []
        self.truncated = False
        self._stack: list[str | None] = []
        self._text: list[str] | None = None
        self._size = 0

    def start(self, tag: str, attrib: object) -> None:
        name: str | None = tag
        if tag.startswith("{"):
            space, _, local = tag[1:].partition("}")
            name = local if space == SITEMAP_NS else None
        if not self._stack:
            if name not in ("urlset", "sitemapindex"):
                raise _Bad
            self.kind = "urlset" if name == "urlset" else "index"
        if len(self._stack) >= _MAX_DEPTH:
            raise _Bad
        self._stack.append(name)
        parent = "url" if self.kind == "urlset" else "sitemap"
        if len(self._stack) == 3 and name == "loc" and self._stack[1] == parent:
            self._text, self._size = [], 0

    def data(self, text: str) -> None:
        if self._text is not None:
            self._size += len(text)
            if self._size > connector_api.MAX_URL_BYTES:
                raise _Bad
            self._text.append(text)

    def end(self, tag: str) -> None:
        if self._text is not None:
            text = "".join(self._text).strip(_TEXT_WHITESPACE)
            self._text = None
            if len(self.locations) >= MAX_SITEMAP_ENTRIES:
                self.truncated = True
                raise _Stop
            self.locations.append(text)
        self._stack.pop()

    def close(self) -> None:
        return None


def _xml(body: bytes) -> Sitemap | SitemapError:
    target = _Target()
    parser = ElementTree.XMLParser(
        target=target, forbid_dtd=True, forbid_entities=True, forbid_external=True
    )
    try:
        for start in range(0, len(body), _CHUNK):
            parser.feed(body[start : start + _CHUNK])
        parser.close()
    except _Stop:
        pass
    except (_Bad, ValueError, SyntaxError, LookupError, UnicodeError):
        return SitemapError(INVALID)
    if target.kind == "":
        return SitemapError(INVALID)
    return Sitemap(target.kind, tuple(target.locations), target.truncated)


def _text(body: bytes) -> Sitemap | SitemapError:
    try:
        text = body.decode("utf-8").removeprefix("\ufeff")
    except UnicodeDecodeError:
        return SitemapError(INVALID)
    found: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip(_TEXT_WHITESPACE)
        if line == "":
            continue
        if len(line) > connector_api.MAX_URL_BYTES:
            return SitemapError(INVALID)
        if len(found) >= MAX_SITEMAP_ENTRIES:
            return Sitemap("urlset", tuple(found), True)
        found.append(line)
    return Sitemap("urlset", tuple(found))


def _gunzip(content: bytes, max_bytes: int) -> bytes | SitemapError:
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = stream.decompress(content, max_bytes + 1)
    except zlib.error:
        return SitemapError(INVALID)
    if len(out) > max_bytes:
        return SitemapError(TOO_LARGE)
    if not stream.eof or stream.unused_data:
        return SitemapError(INVALID)
    return out


def parse(content: bytes, media_type: str | None, max_bytes: int) -> Sitemap | SitemapError:
    """The sitemap in ``content`` (see the module docstring); never raises for any ``bytes``."""
    if type(content) is not bytes or type(max_bytes) is not int or max_bytes < 1:
        raise connector_api.InvalidValue("content must be bytes and max_bytes a positive int")
    if media_type is not None and type(media_type) is not str:
        raise connector_api.InvalidValue("media_type must be a string or None")
    kind = (media_type or "").lower()
    zipped = content[:2] == b"\x1f\x8b"
    if zipped:
        unpacked = _gunzip(content, max_bytes)
        if isinstance(unpacked, SitemapError):
            return unpacked
        content, kind = unpacked, ""
    elif len(content) > max_bytes:
        return SitemapError(TOO_LARGE)
    body = content.lstrip(_WHITESPACE)
    probe = body.removeprefix(_BOM).lstrip(_WHITESPACE)
    if probe[:1] == b"<" or kind in _XML_TYPES:
        return _xml(body)
    if kind == "text/plain" or zipped:
        return _text(content)
    return SitemapError(INVALID)
