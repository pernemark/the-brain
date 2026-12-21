"""What a link target is: an absolute http(s) URL, a relative link, or refused (pure, M09-3
criteria 3 and 4)."""

from __future__ import annotations

import re

from brain.core.text_policy import MAX_KEY_BYTES
from brain.references.reference import CONTROL_CHARS
from brain.references.url_calc import normalize_url

_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}:")
_HTTP = re.compile(r"https?://", re.IGNORECASE)

# (kind, target) when taken, (None, reason) when refused.
Outcome = tuple[str | None, str]


def classify_link(raw: str) -> Outcome | None:
    """Classify one link target (empty targets are no candidate: ``None``)."""
    if raw == "":
        return None
    if raw.startswith("//"):
        return None, "scheme"
    if _SCHEME.match(raw):
        if _HTTP.match(raw):
            target, reason = normalize_url(raw)
            return ("url", target) if target is not None else (None, reason or "invalid")
        return None, "scheme"
    rest = raw.partition("#")[0]
    if rest == "":
        return None, "fragment_only"
    target = "rel:" + rest
    if len(target) > MAX_KEY_BYTES:
        return None, "too_long"
    if CONTROL_CHARS.search(target):
        return None, "invalid"
    try:
        if len(target.encode("utf-8")) > MAX_KEY_BYTES:
            return None, "too_long"
    except UnicodeEncodeError:
        return None, "invalid"
    return "relative_link", target
