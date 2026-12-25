"""A tool call as one request to the operator app, or a refusal (pure, no I/O;
``docs/work/M13-15.md`` decisions 5 and 6).

The SDK checks neither a tool's name nor its arguments, so this module does, against the schemas
that ``tools/list`` shows: an unknown tool, an unknown field, a missing one, a wrong type and a
value outside the bounds are refused before the app is asked. So is an id that would be put into a
path in any other form than the one that the API gives out, and text that is no Unicode text (a lone
surrogate), which no query can hold. What else a query may hold is the route's to say.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from brain.operations import fact_query_policy as routes
from brain.operations.mcp_answer_calc import Refused, families, invalid, sources_page
from brain.operations.mcp_texts import (
    CHECK_DATABASE_ROLES,
    GET_COLLECTION,
    GET_METRICS,
    GET_OPERATOR,
    GET_SOURCE,
    LIST_COLLECTIONS,
    LIST_GAPS,
    LIST_SOURCES,
    LIST_STALLS,
    SCHEMAS,
)

UNKNOWN_TOOL: Final = "unknown_tool"
DEFAULT_LIMIT: Final = 100

_UUID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TYPES: Final[Mapping[str, type]] = {
    "string": str,
    "integer": int,
    "boolean": bool,
    "array": list,
}
_FACTS: Final[Mapping[str, str]] = {
    LIST_GAPS: routes.GAPS,
    LIST_COLLECTIONS: routes.COLLECTIONS,
    GET_COLLECTION: routes.COLLECTION,
    GET_OPERATOR: routes.OPERATOR,
    CHECK_DATABASE_ROLES: routes.DATABASE_ROLES,
    LIST_STALLS: routes.STALLS,
}
"""The tools whose arguments are the query of a route, by the same names (``docs/work/M13-20.md``
decision 2)."""


@dataclass(frozen=True, repr=False)
class AppCall:
    """``path`` is ASCII and holds nothing that would need decoding. ``shown`` makes the tool's
    text of the route's body when that is a 200. ``query`` is checked text, which is encoded where
    the request is made (``brain.core.asgi_call``)."""

    path: str
    shown: Callable[[str], str]
    query: tuple[tuple[str, str], ...] = ()

    def __repr__(self) -> str:
        return "<AppCall>"


def _fits(value: object, schema: Mapping[str, Any]) -> bool:
    # By exact type: ``True`` is no integer, and neither is ``1.0``.
    if type(value) is not _TYPES[schema["type"]]:
        return False
    if type(value) is int:
        least: int = schema["minimum"]
        most: int = schema["maximum"]
        return least <= value <= most
    if isinstance(value, list):
        return len(value) >= schema["minItems"] and all(
            _fits(entry, schema["items"]) for entry in value
        )
    return "enum" not in schema or value in schema["enum"]


def _checked(name: str, arguments: Mapping[str, Any]) -> None:
    fields = SCHEMAS[name]["properties"]
    for field in arguments:
        if field not in fields:
            raise invalid()  # an unknown name is the client's own text: it is not repeated
    for field in SCHEMAS[name]["required"]:
        if field not in arguments:
            raise invalid(field)
    for field, value in arguments.items():
        if not _fits(value, fields[field]):
            raise invalid(field)


def _whole(body: str) -> str:
    return body


def _written(field: str, value: object) -> str:
    """A checked argument as the query has it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    if any("\ud800" <= char <= "\udfff" for char in text):
        raise invalid(field)
    return text


def app_call(name: str, arguments: Mapping[str, Any] | None) -> AppCall:
    """The request for the call ``name(arguments)``. :class:`Refused` when nothing may be asked."""
    if name not in SCHEMAS:
        raise Refused(UNKNOWN_TOOL)
    given = {} if arguments is None else arguments
    _checked(name, given)
    if name == LIST_SOURCES:
        state, after = given.get("state"), given.get("after")
        limit = given.get("limit", DEFAULT_LIMIT)
        return AppCall("/api/sources", lambda body: sources_page(body, state, after, limit))
    if name == GET_SOURCE:
        if _UUID.fullmatch(given["source"]) is None:
            raise invalid("source")
        return AppCall(f"/api/sources/{given['source']}", _whole)
    if name in _FACTS:
        query = tuple((field, _written(field, value)) for field, value in given.items())
        return AppCall(_FACTS[name], _whole, query)
    if name == GET_METRICS:
        names = given.get("names")
        return AppCall("/metrics", _whole if names is None else lambda body: families(body, names))
    raise Refused(UNKNOWN_TOOL)
