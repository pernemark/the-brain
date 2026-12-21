"""The rule for the embeddings endpoint setting (``docs/work/M08-1.md`` 4). Pure; no I/O."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")


def endpoint_ok(value: str) -> bool:
    """An ``http`` or ``https`` URL with a host, no credentials, query or fragment, and an
    optional path prefix of plain segments without a trailing slash."""
    if not value.isascii() or any(char <= " " or char == "\x7f" for char in value):
        return False
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 (raises ValueError for a bad port)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return False
    if parts.query or parts.fragment or "?" in value or "#" in value or ";" in parts.path:
        return False
    if parts.path in ("", "/"):
        return True
    segments = parts.path.split("/")[1:]
    return all(_PATH_SEGMENT.fullmatch(s) is not None and s not in (".", "..") for s in segments)
