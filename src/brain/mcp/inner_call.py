"""The headers of the one request that a tool call makes to the read API inside this process
(``docs/work/M10-7.md`` decision 3). ``brain.core.asgi_call`` makes it.
"""

from __future__ import annotations

from typing import Final

from brain.core.asgi_call import RawHeaders

SOURCES: Final = b"x-brain-sources"
FORWARDED: Final = frozenset({b"authorization", SOURCES, b"x-forwarded-for", b"x-request-id"})
"""The only headers of a request that reach the read API, as they came, repeats included."""


def forwarded(headers: RawHeaders, sources: str | None) -> RawHeaders:
    """What to send for a request with ``headers``; ``sources`` replaces its own scope header."""
    kept = [pair for pair in headers if pair[0].lower() in FORWARDED]
    if sources is None:
        return kept
    others = [pair for pair in kept if pair[0].lower() != SOURCES]
    return [*others, (SOURCES, sources.encode("ascii"))]
