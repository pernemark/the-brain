"""The queries of the operator's fact routes and the refusals (pure, no I/O; ``docs/work/M13-20.md``
decisions 1, 4 and 6).

A query has exactly the keys of its route, each once. The texts are fixed and repeat nothing of
what was sent: ``field`` is one of our names, and None where the request has another. A source is
named by its id, in the one form in which the API gives it out; any other text names no source.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Final, NamedTuple
from uuid import UUID

from brain.operations.gap_page_calc import NONE, Place

GAPS: Final = "/api/gaps"
COLLECTIONS: Final = "/api/collections"
COLLECTION: Final = "/api/collection"
OPERATOR: Final = "/api/operator"
DATABASE_ROLES: Final = "/api/database-roles"
STALLS: Final = "/api/stalls"

NOT_FOUND: Final = "not_found"
INVALID: Final = "invalid"
BUSY: Final = "busy"
OLD_SERVER: Final = "old_server"

DEFAULT_LIMIT: Final = 100
MAX_ROWS: Final = 500
MAX_COLLECTIONS: Final = 1000
MAX_SECONDS: Final = 120
DEFAULT_PREFIX: Final = "brain"

_STATUS: Final[Mapping[str, int]] = MappingProxyType(
    {NOT_FOUND: 404, BUSY: 409, OLD_SERVER: 409, INVALID: 422}
)
_TEXTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        BUSY: "Another long read is running. Try again when it has ended.",
        OLD_SERVER: "The check needs PostgreSQL 16 or later.",
        INVALID: "The query is not valid.",
    }
)
_NO_SUCH: Final[Mapping[str | None, str]] = MappingProxyType(
    {
        "source": "There is no such source.",
        "collection": "There is no such collection.",
        "name": "There is no such identity.",
    }
)
_DIGITS: Final = re.compile(r"[1-9][0-9]{0,3}")
_FLAGS: Final[Mapping[str, bool]] = MappingProxyType({"true": True, "false": False})


class Refused(Exception):
    """The request is refused. ``code`` is one of the four above; ``field`` is a key of the route's
    query or None. Holds nothing of what was sent."""

    def __init__(self, code: str, field: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.field = field

    def answer(self) -> tuple[int, dict[str, Any]]:
        """The status and the body."""
        text = _NO_SUCH[self.field] if self.code == NOT_FOUND else _TEXTS[self.code]
        error = {"code": self.code, "field": self.field, "message": text}
        return _STATUS[self.code], {"error": error}


def _id(text: str) -> UUID:
    found = UUID(text)
    if str(found) != text:
        raise ValueError  # one of the other forms that Python reads
    return found


def _source(text: str) -> UUID:
    try:
        return _id(text)
    except ValueError:
        raise Refused(NOT_FOUND, "source") from None


def _text(text: str) -> str:
    if "\0" in text:
        raise ValueError
    return text


def _flag(text: str) -> bool:
    if text not in _FLAGS:
        raise ValueError
    return _FLAGS[text]


def _up_to(most: int) -> Callable[[str], int]:
    def number(text: str) -> int:
        if _DIGITS.fullmatch(text) is None or int(text) > most:
            raise ValueError
        return int(text)

    return number


def _place(text: str) -> Place:
    """What ``gap_page_calc.shown`` writes, and nothing else."""
    source, dot, collection = text.partition(".")
    if not dot:
        return Place(_id(source), whole=True)
    return Place(_id(source), None if collection == NONE else _id(collection))


class _Key(NamedTuple):
    read: Callable[[str], Any]
    default: Any = None
    required: bool = False


_KEYS: Final[Mapping[str, Mapping[str, _Key]]] = MappingProxyType(
    {
        GAPS: {
            "source": _Key(_source),
            "only_gaps": _Key(_flag, False),
            "after": _Key(_place),
            "limit": _Key(_up_to(MAX_ROWS), DEFAULT_LIMIT),
            "timeout_seconds": _Key(_up_to(MAX_SECONDS)),
        },
        COLLECTIONS: {
            "source": _Key(_source, required=True),
            "after": _Key(_text),
            "limit": _Key(_up_to(MAX_COLLECTIONS), DEFAULT_LIMIT),
        },
        COLLECTION: {
            "source": _Key(_source, required=True),
            "collection": _Key(_text, required=True),
        },
        OPERATOR: {"name": _Key(_text, required=True)},
        DATABASE_ROLES: {"prefix": _Key(_text, DEFAULT_PREFIX)},
        STALLS: {
            "source": _Key(_source),
            "after": _Key(_id),
            "limit": _Key(_up_to(MAX_ROWS), DEFAULT_LIMIT),
        },
    }
)


def checked(route: str, pairs: Sequence[tuple[str, str]] | None) -> dict[str, Any]:
    """The value of every key of ``route``, the default for one that was not sent.
    :class:`Refused` otherwise; None: the query could not be read as pairs of UTF-8 text."""
    keys = _KEYS[route]
    if pairs is None or any(name not in keys for name, _ in pairs):
        raise Refused(INVALID)
    given = dict(pairs)
    for name, key in keys.items():
        sent = sum(1 for each, _ in pairs if each == name)
        if sent > 1 or (key.required and not sent):
            raise Refused(INVALID, name)
    found: dict[str, Any] = {}
    for name, key in keys.items():
        try:
            found[name] = key.read(given[name]) if name in given else key.default
        except ValueError:
            raise Refused(INVALID, name) from None
    if route == GAPS and found["source"] is not None:
        after: Place | None = found["after"]
        if after is not None and after.source_id != found["source"]:
            raise Refused(INVALID, "after")
    return found
