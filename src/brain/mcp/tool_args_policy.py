"""A tool call as one request to the read API, or a refusal (pure, no I/O;
``docs/work/M10-7.md`` decisions 1 and 4).

The SDK checks neither the tool's name nor its arguments, so this module does, against the schemas
that ``tools/list`` shows: an unknown tool, an unknown field, a missing one and a wrong type are
refused here. So is what could not be put in the request as it was meant: an id that is no UUID, a
text that has no UTF-8 form, a type name that holds the comma it would be joined with. Every other
rule (lengths, bounds, anchors, predicates, the number of sources) is the route's own.

``sources`` narrows the run and never widens it. No ``X-Brain-Sources`` header means every source
of the caller and an empty one means none (``brain.api.run_headers.run_scope``), so an empty list
is sent as an empty header, and a list with a source that the request's own header does not hold is
refused: the read API would see the intersection only, and could not warn that one was dropped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from brain.api.refusals import INVALID_REQUEST, INVALID_SOURCES, NOT_FOUND
from brain.api.run_headers import InvalidRunHeader, path_id, run_scope
from brain.mcp.tool_texts import READ, RELATED, SCHEMAS, SEARCH

UNKNOWN_TOOL: Final = "unknown_tool"
SOURCES_NOT_IN_RUN: Final = "sources_not_in_run"

_PATHS: Final = {READ: "/read/{}", RELATED: "/related/{}"}
# A larger number is no place in any text, and ``str`` of one is not free (or is refused).
_NUMBERS: Final = 10**18


class Refused(ValueError):
    """A call that is not passed on. ``detail`` is one of the fixed texts, never a value."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True, repr=False)
class ApiCall:
    """``path`` is ASCII, and ``query`` is not encoded yet. ``sources`` is the one
    ``X-Brain-Sources`` value to send; ``None`` leaves the request's own headers as they came."""

    path: str
    query: tuple[tuple[str, str], ...]
    sources: str | None

    def __repr__(self) -> str:
        return "<ApiCall>"


def _fits(value: object, kind: str) -> bool:
    if kind == "string":
        return type(value) is str
    if kind == "integer":  # not ``True``, and not ``1.0``
        return type(value) is int and -_NUMBERS < value < _NUMBERS
    return type(value) is list and all(type(entry) is str for entry in value)


def _checked(name: str, arguments: Mapping[str, Any]) -> None:
    schema = SCHEMAS[name]
    fields = schema["properties"]
    if not (
        all(field in fields for field in arguments)
        and all(field in arguments for field in schema["required"])
        and all(_fits(value, fields[field]["type"]) for field, value in arguments.items())
    ):
        raise Refused(INVALID_REQUEST)


def _sources(asked: Sequence[str] | None, header: list[str]) -> str | None:
    """The header to send for the argument ``sources``, given the request's own header values."""
    if asked is None:
        return None
    try:
        held = run_scope(header)
    except InvalidRunHeader:
        return None  # the read API refuses the headers as they came
    wanted = [path_id(entry) for entry in asked]
    if None in wanted:
        raise Refused(INVALID_SOURCES)
    if held is not None and not held.issuperset(wanted):
        raise Refused(SOURCES_NOT_IN_RUN)
    return ",".join(asked)


def _value(value: str | int | list[str]) -> str:
    if isinstance(value, list):
        if any("," in entry for entry in value):
            raise Refused(INVALID_REQUEST)
        value = ",".join(value)
    text = str(value)
    if any("\ud800" <= character <= "\udfff" for character in text):
        raise Refused(INVALID_REQUEST)  # half of a surrogate pair
    return text


def _query(arguments: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple(
        (field, _value(value))
        for field, value in arguments.items()
        if field not in ("asset", "sources")
    )


def api_call(name: str, arguments: Mapping[str, Any] | None, header: list[str]) -> ApiCall:
    """The request for the call ``name(arguments)`` of a request whose ``X-Brain-Sources`` values
    are ``header``. :class:`Refused` when nothing may be asked."""
    if name not in SCHEMAS:
        raise Refused(UNKNOWN_TOOL)
    given = {} if arguments is None else arguments
    _checked(name, given)
    path = "/search"
    if name != SEARCH:
        asset = path_id(given["asset"])
        if asset is None:
            raise Refused(NOT_FOUND)
        path = _PATHS[name].format(asset)
    return ApiCall(path, _query(given), _sources(given.get("sources"), header))
