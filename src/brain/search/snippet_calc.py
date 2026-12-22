"""The snippet of a passage (``docs/work/M08-4.md`` 6). Pure: no I/O."""

from __future__ import annotations

import re
from typing import Final

SNIPPET_CHARS: Final = 300
SNIPPET_LEAD: Final = 100
MAX_QUERY_TOKENS: Final = 32


def snippet(body: str, text: str) -> str:
    """At most :data:`SNIPPET_CHARS` characters of ``body``, from a little before the first place
    where any word of ``text`` occurs, or from the start. Positions are those of ``body`` itself:
    it is never case-folded, which could change its length."""
    tokens = text.split()[:MAX_QUERY_TOKENS]
    found = re.search("|".join(re.escape(token) for token in tokens), body, re.IGNORECASE)
    start = 0 if found is None else max(found.start() - SNIPPET_LEAD, 0)
    return body[start : start + SNIPPET_CHARS]
