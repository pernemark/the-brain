"""The query parameters of ``related`` (pure, no I/O; ``docs/work/M10-5.md`` decision 1).

``types`` (predicates, comma-separated; default all), ``depth`` (1 to 3, default 1) and ``limit``
(edges, 1 to 200, default 50), each at most once. A number is ASCII digits without a leading zero.
Anything else, an unknown parameter name included, is refused, so that a misspelt ``type=`` cannot
silently widen the answer.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from brain.relationships.vocabulary_policy import is_predicate

MAX_DEPTH: Final = 3
MAX_LIMIT: Final = 200
DEFAULT_DEPTH: Final = 1
DEFAULT_LIMIT: Final = 50
_NAMES: Final = ("types", "depth", "limit")
_NUMBER: Final = re.compile(r"[1-9][0-9]{0,2}")
_INVALID: Final = "the query parameters are not valid"


class InvalidQuery(ValueError):
    """A query that is not accepted. The text never holds a value."""


@dataclass(frozen=True)
class RelatedQuery:
    types: frozenset[str] | None
    depth: int
    limit: int


def _number(value: str | None, default: int, most: int) -> int:
    if value is None:
        return default
    if _NUMBER.fullmatch(value) is None or int(value) > most:
        raise InvalidQuery(_INVALID)
    return int(value)


def _types(value: str | None) -> frozenset[str] | None:
    if value is None:
        return None
    names = value.split(",")
    if not all(is_predicate(name) for name in names):
        raise InvalidQuery(_INVALID)
    return frozenset(names)


def parse(items: Sequence[tuple[str, str]]) -> RelatedQuery:
    """The query of the ``(name, value)`` pairs as sent, repeats included."""
    given = dict(items)
    if len(given) != len(items) or not all(name in _NAMES for name in given):
        raise InvalidQuery(_INVALID)
    return RelatedQuery(
        _types(given.get("types")),
        _number(given.get("depth"), DEFAULT_DEPTH, MAX_DEPTH),
        _number(given.get("limit"), DEFAULT_LIMIT, MAX_LIMIT),
    )
