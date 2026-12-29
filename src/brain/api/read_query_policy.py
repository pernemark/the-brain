"""The query parameters of ``read`` (pure, no I/O; ``docs/work/M10-4.md`` decision 1).

``revision`` and ``range`` are the ``revision`` and ``anchor`` of a citation, as sent there; absent
they mean the current revision and the whole item. ``start`` (an offset in characters, default 0)
and ``limit`` (characters, 1 to 100,000, default 20,000) cut the text. ``form`` has the one value
``extracted``: the text of the stored extraction, never the source (``docs/work/M10-20.md``). Each
at most once. A number is ASCII digits without a leading zero. An unknown name is refused.

``start`` above 0 needs ``revision``: the pieces of one text must come from one revision, and the
current one can change between two requests.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from brain.core.text_policy import MAX_STORED_KEY_BYTES, text_ok
from brain.extraction.anchor_calc import parse_anchor
from brain.extraction.anchors import Anchor
from brain.extraction.errors import InvalidAnchor

DEFAULT_LIMIT: Final = 20_000
MAX_LIMIT: Final = 100_000
_NAMES: Final = ("revision", "range", "start", "limit", "form")
_EXTRACTED: Final = "extracted"
# At most 18 digits: longer ones are not a place in any text, and ``int`` stays cheap.
_NUMBER: Final = re.compile(r"0|[1-9][0-9]{0,17}")
_INVALID: Final = "the query parameters are not valid"


class InvalidQuery(ValueError):
    """A query that is not accepted. The text never holds a value."""


@dataclass(frozen=True, repr=False)
class ReadQuery:
    revision: str | None
    anchor: Anchor | None
    start: int
    limit: int
    extracted: bool

    def __repr__(self) -> str:
        return "<ReadQuery>"


def _number(value: str | None, default: int) -> int | None:
    if value is None:
        return default
    return int(value) if _NUMBER.fullmatch(value) is not None else None


def _anchor(text: str) -> Anchor | None:
    try:
        return parse_anchor(text)
    except InvalidAnchor:
        return None


def parse(items: Sequence[tuple[str, str]]) -> ReadQuery:
    """The query of the ``(name, value)`` pairs as sent, repeats included."""
    given = dict(items)
    if len(given) != len(items) or not all(name in _NAMES for name in given):
        raise InvalidQuery(_INVALID)
    revision, asked = given.get("revision"), given.get("range")
    if revision is not None and not (text_ok(revision, MAX_STORED_KEY_BYTES) and revision.strip()):
        raise InvalidQuery(_INVALID)
    anchor = None if asked is None else _anchor(asked)
    form = given.get("form")
    start, limit = _number(given.get("start"), 0), _number(given.get("limit"), DEFAULT_LIMIT)
    if (
        (asked is not None and anchor is None)
        or start is None
        or limit is None
        or not 1 <= limit <= MAX_LIMIT
        or (start > 0 and revision is None)
        or form not in (None, _EXTRACTED)
    ):
        raise InvalidQuery(_INVALID)
    return ReadQuery(revision, anchor, start, limit, form == _EXTRACTED)
