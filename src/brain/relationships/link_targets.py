"""Target keys of the link job (M09-8 decisions 1 and 2): character references of raw HTML and the
``rel:`` rewrite. Nothing here fetches or opens anything (spec D11).

Not a pure-suffixed module because it uses ``urllib.parse``; it does no I/O.
"""

from __future__ import annotations

import html
import re
from urllib.parse import urljoin

from brain.references.html_link_calc import decode_references, unquoted_values
from brain.references.repo_path_policy import join_repo_path
from brain.references.url_calc import normalize_url
from brain.relationships import vocabulary_policy as vocab

_SPANS = re.compile(
    r"""\bhref[ \t\r\n]*=[ \t\r\n]*(?:"[^"]*"|'[^']*')|https?://[^\s<>"`]*""", re.IGNORECASE
)
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}:")
_HTTP = re.compile(r"https?://", re.IGNORECASE)


def decode_numeric(text: str) -> str:
    """Raw HTML with the numeric character references of ``href`` values and URLs decoded, so that
    their ``#`` is not read as the start of a fragment. A reference for ``&`` stays one that
    ``_unescaped`` decodes. No line break is added or removed."""
    spans = [found.span() for found in _SPANS.finditer(text)]
    spans.extend(unquoted_values(text))
    return decode_references(text, spans, "&amp;")[0]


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
