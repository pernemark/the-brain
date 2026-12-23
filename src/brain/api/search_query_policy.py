"""The query parameters of ``search`` (pure, no I/O; ``docs/work/M10-3.md`` decisions 1 and 2).

``query`` (required) and ``limit`` (results, 1 to 50, default 10), each at most once. A number is
ASCII digits without a leading zero. The text is searched as sent: not trimmed, not folded. The
filter of the spec is the scope of the run (``X-Brain-Sources``), so there is no parameter for it:
``source`` or ``filters`` is an unknown name and refused, and nobody believes that a filter was
applied that was not.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from brain.search.document_query_policy import accepts

DEFAULT_LIMIT: Final = 10
MAX_LIMIT: Final = 50
_NAMES: Final = ("query", "limit")
_NUMBER: Final = re.compile(r"[1-9][0-9]?")
_INVALID: Final = "the query parameters are not valid"


class InvalidQuery(ValueError):
    """A query that is not accepted. The text never holds a value."""


@dataclass(frozen=True, repr=False)
class SearchQuery:
    text: str
    limit: int

    def __repr__(self) -> str:
        return "<SearchQuery>"


def parse(items: Sequence[tuple[str, str]]) -> SearchQuery:
    """The query of the ``(name, value)`` pairs as sent, repeats included."""
    given = dict(items)
    if len(given) != len(items) or not all(name in _NAMES for name in given):
        raise InvalidQuery(_INVALID)
    text = given.get("query")
    if text is None or not accepts(text):
        raise InvalidQuery(_INVALID)
    number = given.get("limit")
    if number is None:
        return SearchQuery(text, DEFAULT_LIMIT)
    if _NUMBER.fullmatch(number) is None or int(number) > MAX_LIMIT:
        raise InvalidQuery(_INVALID)
    return SearchQuery(text, int(number))
