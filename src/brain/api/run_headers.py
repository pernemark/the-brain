"""The request values a run reads, parsed strictly. Pure: no I/O.

- ``Authorization``: exactly one header, ``Bearer <token>`` (the scheme in any case, one space,
  an RFC 6750 ``b64token``). The token's length is bounded by ``brain.core.identity.authenticate``.
- ``X-Brain-Sources``: the requested run scope. Absent means no run scope (the entitlement's own
  sources); present at most once, as comma-separated UUIDs in ``8-4-4-4-12`` hex form, in either
  case and normalised (optional spaces or tabs around each), at most :data:`MAX_RUN_SOURCES`
  entries. A value that is empty or only blank is the empty scope, never the whole entitlement.
- A path id (:func:`path_id`): one UUID in the same form, or ``None``; a route answers ``None``
  exactly as it answers an item that is invisible or missing.

Anything else raises :class:`InvalidRunHeader`, whose message never carries the header's value.
"""

from __future__ import annotations

import re
from typing import Final
from uuid import UUID

MAX_RUN_SOURCES: Final = 100

# ASCII literal classes: `re` never lets a non-ASCII character match them.
_BEARER = re.compile(r"[Bb][Ee][Aa][Rr][Ee][Rr] ([A-Za-z0-9._~+/-]+=*)")
_UUID = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")
_BLANK = " \t"


class InvalidRunHeader(ValueError):
    """A run header is missing, repeated or malformed. Fixed text."""


def bearer_token(values: list[str]) -> str:
    """The token of the single ``Authorization: Bearer <token>`` header."""
    if len(values) != 1:
        raise InvalidRunHeader("exactly one Authorization header is required")
    match = _BEARER.fullmatch(values[0])
    if match is None:
        raise InvalidRunHeader("the Authorization header is not Bearer <token>")
    return match.group(1)


def run_scope(values: list[str]) -> frozenset[UUID] | None:
    """The requested sources, or None when no ``X-Brain-Sources`` header was sent."""
    if not values:
        return None
    if len(values) != 1:
        raise InvalidRunHeader("X-Brain-Sources may be sent once")
    text = values[0].strip(_BLANK)
    if not text:
        return frozenset()
    entries = text.split(",")
    if len(entries) > MAX_RUN_SOURCES:
        raise InvalidRunHeader("X-Brain-Sources holds too many entries")
    sources: set[UUID] = set()
    for entry in entries:
        candidate = entry.strip(_BLANK)
        if _UUID.fullmatch(candidate) is None:
            raise InvalidRunHeader("X-Brain-Sources holds an entry that is not a UUID")
        sources.add(UUID(candidate))
    return frozenset(sources)


def path_id(text: str) -> UUID | None:
    """The UUID named by a path segment (``8-4-4-4-12`` hex, either case, normalised), or None."""
    if type(text) is not str or _UUID.fullmatch(text) is None:
        return None
    return UUID(text)
