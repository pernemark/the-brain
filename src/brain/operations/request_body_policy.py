"""What comes with the requests of an operator, and how they are refused (``docs/work/M13-18.md``,
"The contract"). Pure, no I/O.

The states are named here for the tools too: their modules reach nothing else of the requests (rule
``mcp-requests``). What a step may hold is judged by ``brain.core.operator_request_policy``. No
text repeats a value.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final, NoReturn
from uuid import UUID

REQUESTS: Final = "/api/requests"
STATES: Final = (
    *("waiting", "queued", "running", "done", "failed"),
    *("rejected", "withdrawn", "expired", "lost"),
)
MAX_ASK_BYTES: Final = 256 * 1024
MAX_EMPTY_BYTES: Final = 4 * 1024
MAX_NUMBER: Final = 10**18 - 1
MAX_LIMIT: Final = 100
DEFAULT_LIMIT: Final = 50

SOURCE: Final = "source"
DIGEST: Final = "expected_digest"
STEPS: Final = "steps"
STATE: Final = "state"
BEFORE: Final = "before"
LIMIT: Final = "limit"

NOT_FOUND: Final = "not_found"
CHANGED: Final = "changed"
REMOVED: Final = "removed"
ALREADY_WAITING: Final = "already_waiting"
TOO_MANY: Final = "too_many_requests"
EXPIRED: Final = "expired"
ALREADY_DECIDED: Final = "already_decided"
NOT_YOURS: Final = "not_yours"
TOO_LARGE: Final = "too_large"
INVALID: Final = "invalid"

_STATUS: Final[Mapping[str, int]] = MappingProxyType(
    {
        NOT_FOUND: 404,
        **dict.fromkeys((CHANGED, REMOVED, ALREADY_WAITING, TOO_MANY), 409),
        **dict.fromkeys((EXPIRED, ALREADY_DECIDED, NOT_YOURS), 409),
        TOO_LARGE: 413,
        INVALID: 422,
    }
)
_TEXTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        NOT_FOUND: "There is no such request.",
        CHANGED: "The settings were changed since they were read.",
        REMOVED: "This source is removed.",
        ALREADY_WAITING: "Another request for this source is not finished yet.",
        TOO_MANY: "Too many requests over MCP.",
        EXPIRED: "This request is too old.",
        ALREADY_DECIDED: "This request does not wait any more.",
        NOT_YOURS: "Another caller asked for this request.",
        TOO_LARGE: "The request is too large.",
        INVALID: "The request is not one that is understood here.",
    }
)
_NO_SOURCE: Final = "There is no such source."
_STEPS_TEXT: Final = (
    "These steps are not right, need a person who confirms them, or cannot be asked for here."
)
_NUMBER: Final = re.compile(r"[1-9][0-9]{0,17}")
_LIMIT: Final = re.compile(r"[1-9][0-9]{0,2}")
_UUID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class Refused(Exception):
    """A request that is refused. ``number``: the one that is in the way. ``retry_after``: seconds.
    Holds nothing of what was sent."""

    def __init__(
        self,
        code: str,
        field: str | None = None,
        *,
        number: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.field = field
        self.number = number
        self.retry_after = retry_after

    def answer(self, *, asking: bool) -> tuple[int, dict[str, Any]]:
        """The status and the body. Whoever asks is told ``number`` and ``retry_after`` too."""
        text = _TEXTS[self.code]
        if self.code == NOT_FOUND and self.field == SOURCE:
            text = _NO_SOURCE
        elif self.code == INVALID and self.field == STEPS:
            text = _STEPS_TEXT
        error: dict[str, Any] = {"code": self.code, "field": self.field, "message": text}
        if asking:
            error |= {"number": self.number, "retry_after": self.retry_after}
        return _STATUS[self.code], {"error": error}


@dataclass(frozen=True, repr=False)
class Asked:
    """The body of an ask: its three keys, each of the right JSON type."""

    source_id: UUID | None
    expected_digest: str | None
    steps: list[Any]

    def __repr__(self) -> str:
        return "<Asked>"


@dataclass(frozen=True)
class Page:
    """The query of the list."""

    states: tuple[str, ...] | None
    before: int | None
    limit: int


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError  # a key twice: two readers could take different values
    return found


def _constant(_: str) -> NoReturn:
    raise ValueError  # NaN and the infinities are not JSON


def _keys(raw: bytes, *keys: str) -> dict[str, Any]:
    """The object with exactly these keys, each key of each object in it once. The errors of the
    parser would carry the body, so they end here."""
    found: object = None
    with suppress(ValueError, RecursionError):
        found = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
    if type(found) is not dict or found.keys() != set(keys):
        raise Refused(INVALID)
    return found


def asked(raw: bytes) -> Asked:
    """The body of an ask, or :class:`Refused`. What the steps say is not judged here."""
    found = _keys(raw, SOURCE, DIGEST, STEPS)
    source, digest, steps = found[SOURCE], found[DIGEST], found[STEPS]
    if source is not None and (type(source) is not str or _UUID.fullmatch(source) is None):
        raise Refused(INVALID, SOURCE)
    if digest is not None and type(digest) is not str:
        raise Refused(INVALID, DIGEST)
    if type(steps) is not list:
        raise Refused(INVALID, STEPS)
    return Asked(None if source is None else UUID(source), digest, steps)


def nothing(raw: bytes) -> None:
    """The body ``{}``."""
    _keys(raw)


def number_of(text: str) -> int | None:
    """The number in a path; None when it is no number of a request."""
    return int(text) if _NUMBER.fullmatch(text) else None


def page_of(pairs: Sequence[tuple[str, str]]) -> Page:
    """What the parsed query of the list says, or :class:`Refused`."""
    if not {name for name, _ in pairs} <= {STATE, BEFORE, LIMIT}:
        raise Refused(INVALID)
    given = dict(pairs)
    for name in given:
        if sum(1 for each, _ in pairs if each == name) > 1:
            raise Refused(INVALID, name)
    state, before = given.get(STATE), given.get(BEFORE)
    limit = given.get(LIMIT, str(DEFAULT_LIMIT))
    if state is not None and state not in STATES:
        raise Refused(INVALID, STATE)
    if before is not None and _NUMBER.fullmatch(before) is None:
        raise Refused(INVALID, BEFORE)
    if _LIMIT.fullmatch(limit) is None or int(limit) > MAX_LIMIT:
        raise Refused(INVALID, LIMIT)
    return Page(
        None if state is None else (state,), None if before is None else int(before), int(limit)
    )
