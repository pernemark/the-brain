"""Target keys of the link job (M09-8 decisions 1 and 2): character references of raw HTML and the
``rel:`` rewrite. Nothing here fetches or opens anything (spec D11).

Not a pure-suffixed module because it uses ``urllib.parse``; it does no I/O.
"""

from __future__ import annotations

import html
import re
import unicodedata
from urllib.parse import urljoin

from brain.references.repo_path_policy import join_repo_path
from brain.references.url_calc import normalize_url
from brain.relationships import vocabulary_policy as vocab

_SPANS = re.compile(
    r"""\bhref[ \t\r\n]*=[ \t\r\n]*(?:"[^"]*"|'[^']*')|https?://[^\s<>"`]*""", re.IGNORECASE
)
# Digits are bounded so that ``int`` inside ``html.unescape`` cannot fail; longer runs stay.
_NUMERIC = re.compile(r"&#(?:[xX][0-9a-fA-F]{1,16}(?![0-9a-fA-F])|[0-9]{1,16}(?![0-9]));?")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}:")
_HTTP = re.compile(r"https?://", re.IGNORECASE)
_NEVER = "\"'<>`"


def _without_hash(match: re.Match[str]) -> str:
    reference = match.group()
    char = html.unescape(reference)
    if char == "&":
        return "&amp;" if reference.endswith(";") else "&amp"
    # A space makes the parser refuse a link and ends a bare URL.
    if len(char) != 1 or char in _NEVER or char.isspace() or unicodedata.category(char) == "Cc":
        return " "
    return char


def decode_numeric(text: str) -> str:
    """Raw HTML with the numeric character references of ``href`` values and URLs decoded, so that
    their ``#`` is not read as the start of a fragment. No line break is added or removed."""
    return _SPANS.sub(lambda span: _NUMERIC.sub(_without_hash, span.group()), text)


def _unescaped(target: str) -> str | None:
    """A ``url:`` or ``rel:`` target of raw HTML with its character references decoded."""
    prefix, _, rest = target.partition(":")
    value = html.unescape(rest)
    if not value.strip() or vocab.has_control_character(value):
        return None
    if prefix == "url":
        return normalize_url(value)[0]
    if value.startswith("//"):
        return None
    if _SCHEME.match(value):
        return normalize_url(value)[0] if _HTTP.match(value) else None
    value = value.partition("#")[0]
    return f"rel:{value}" if value else None


def _joined(rest: str, base: str) -> str | None:
    try:
        return normalize_url(urljoin(base, rest))[0]
    except ValueError:
        return None


def target_key(target: str, *, from_html: bool, location: str, base: str | None) -> str | None:
    """The object key recorded for a parser target, or ``None`` when it is dropped.

    ``base`` is the URL of a web page (else ``None``); ``location`` is the evidence asset's own.
    """
    found: str | None = target
    if from_html and target.startswith(("url:", "rel:")):
        found = _unescaped(target)
    if found is not None and found.startswith("rel:"):
        rest = found[len("rel:") :]
        if base is not None:
            found = _joined(rest, base) or found
        else:
            joined = join_repo_path(location, rest)
            found = found if joined is None else f"loc:{joined}"
    return found if vocab.is_object_key(found) else None
