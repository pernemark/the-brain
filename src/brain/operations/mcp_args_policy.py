"""A tool call as one request to the operator app, or a refusal (pure, no I/O;
``docs/work/M13-15.md`` decisions 5 and 6, ``docs/work/M13-17.md`` decision 1).

The SDK checks neither a tool's name nor its arguments, so this module does, against the schemas
that ``tools/list`` shows: an unknown tool, an unknown field, a missing one, a wrong type and a
value outside the bounds are refused before the app is asked. So is an id that would be put into a
path in any other form than the one that the API gives out, and text that is no Unicode text (a lone
surrogate), which no query can hold. What else a query may hold is the route's to say, and what the
settings, a name or a schedule in a body mean too.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Final

from brain.operations import console_body_policy as actions
from brain.operations import fact_query_policy as routes
from brain.operations.mcp_answer_calc import Refused, families, invalid, sources_page
from brain.operations.mcp_change_texts import (
    CHANGE_OPERATOR,
    COLLECTION_TOOLS,
    REMOVE_SOURCE,
    RETIRE_COLLECTION,
)
from brain.operations.mcp_identity_texts import (
    CHANGE_IDENTITY,
    DISABLE_IDENTITY,
    GET_IDENTITY,
    LIST_IDENTITIES,
    SET_IDENTITY_PRINCIPALS,
    SET_IDENTITY_SOURCES,
)
from brain.operations.mcp_request_texts import (
    GET_REQUEST,
    LIST_REQUESTS,
    SET_UP_SOURCE,
    TEST_SOURCE,
    WITHDRAW_REQUEST,
)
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
from brain.operations.mcp_write_texts import (
    ADD_SOURCE,
    CHECK_SOURCE,
    DISABLE_SOURCE,
    EDIT_SOURCE,
    SYNC_SOURCE,
    UNAPPROVE_SOURCE,
)
from brain.operations.request_body_policy import DIGEST, REQUESTS, STEPS
from brain.operations.request_body_policy import SOURCE as ASKED_SOURCE

UNKNOWN_TOOL: Final = "unknown_tool"
DEFAULT_LIMIT: Final = 100

_UUID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TYPES: Final[Mapping[str, type]] = {
    "string": str,
    "integer": int,
    "boolean": bool,
    "array": list,
    "object": dict,
    "null": type(None),
}
_IDENTITIES: Final = "/api/identities"
_IDENTITY: Final = "/api/identity"  # as `identity_routes` has them; a test holds them together
_SETS: Final[Mapping[str, str]] = {
    SET_IDENTITY_SOURCES: "sources",
    SET_IDENTITY_PRINCIPALS: "principals",
}
_FACTS: Final[Mapping[str, str]] = {
    LIST_GAPS: routes.GAPS,
    LIST_COLLECTIONS: routes.COLLECTIONS,
    GET_COLLECTION: routes.COLLECTION,
    GET_OPERATOR: routes.OPERATOR,
    CHECK_DATABASE_ROLES: routes.DATABASE_ROLES,
    LIST_STALLS: routes.STALLS,
    LIST_REQUESTS: REQUESTS,
    LIST_IDENTITIES: _IDENTITIES,
    GET_IDENTITY: _IDENTITY,
}
"""The tools whose arguments are the query of a route, by the same names (``docs/work/M13-20.md``
decision 2)."""
_NEW: Final[Mapping[str, str]] = {ADD_SOURCE: "", CHECK_SOURCE: f"/{actions.CHECK}"}
_ON_ONE: Final[Mapping[str, str]] = {
    DISABLE_SOURCE: actions.DISABLE,
    SYNC_SOURCE: actions.SYNC,
    UNAPPROVE_SOURCE: actions.UNAPPROVE,
}
_SOURCES: Final = "/api/sources"


@dataclass(frozen=True, repr=False)
class AppCall:
    """``path`` is ASCII and holds nothing that would need decoding. ``shown`` makes the tool's
    text of the route's body when that is a 200. ``query`` is checked text, which is encoded where
    the request is made (``brain.core.asgi_call``), and ``body`` JSON. ``source`` is the id of the
    one source that the call names, in the form that the API gives out, and ``number`` that of a
    request, both for its record."""

    path: str
    shown: Callable[[str], str]
    query: tuple[tuple[str, str], ...] = ()
    method: str = "GET"
    body: bytes = b""
    source: str = ""
    number: int | None = None

    def __repr__(self) -> str:
        return "<AppCall>"


def _fits(value: object, schema: Mapping[str, Any]) -> bool:
    # By exact type: ``True`` is no integer, and neither is ``1.0``.
    kinds = schema["type"]
    if type(value) not in [_TYPES[each] for each in ([kinds] if type(kinds) is str else kinds)]:
        return False
    if type(value) is int:
        least: int = schema["minimum"]
        most: int = schema["maximum"]
        return least <= value <= most
    if isinstance(value, list):
        return schema["minItems"] <= len(value) <= schema.get("maxItems", len(value)) and all(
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


def _source(given: Mapping[str, Any]) -> str:
    """The id that goes into a path, in the form that the API gives out."""
    source = given["source"]
    if not isinstance(source, str) or _UUID.fullmatch(source) is None:
        raise invalid("source")
    return source


def _body(given: Mapping[str, Any], *fields: str) -> bytes:
    """The body of a console action: each of ``fields``, null for one that was left out. A number
    that JSON does not have is written as Python does, and the route refuses it. In UTF-8, or the
    bound of a request would come before that of the settings; what has none goes as an escape."""
    values = {each: given.get(each) for each in fields}
    try:
        with suppress(UnicodeEncodeError):
            return json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return json.dumps(values).encode("ascii")
    except (ValueError, RecursionError):  # over the limits of Python, whose text holds the value
        pass
    raise invalid("settings")


def _write(name: str, given: Mapping[str, Any]) -> AppCall:
    """The request of a tool of ``mcp_write_texts``."""
    crons = ("schedule", "reconcile_schedule")
    if name in _NEW:
        body = _body(given, "name", "connector_type", "settings", *crons)
        return AppCall(_SOURCES + _NEW[name], _whole, method="POST", body=body)
    source = _source(given)
    path = f"{_SOURCES}/{source}"
    if name == EDIT_SOURCE:
        body = _body(given, "expected_digest", "settings", *crons)
        return AppCall(path, _whole, method="PUT", body=body, source=source)
    return AppCall(f"{path}/{_ON_ONE[name]}", _whole, method="POST", body=b"{}", source=source)


def _test(given: Mapping[str, Any]) -> AppCall:
    """The ask for a connection test. What was left out has its default from the route."""
    source = _source(given)
    step = {"action": "test"} | {
        key: given[key] for key in ("sample", "timeout_seconds") if key in given
    }
    values = {ASKED_SOURCE: source, DIGEST: given[DIGEST], STEPS: [step]}
    body = json.dumps(values).encode("ascii")
    return AppCall(REQUESTS, _whole, method="POST", body=body, source=source)


def _set_up(given: Mapping[str, Any]) -> AppCall:
    """The ask for steps. What each step may hold is the route's to say."""
    return _ask(_source(given), given[DIGEST], given[STEPS])


def _change(name: str, given: Mapping[str, Any]) -> AppCall:
    """The ask of a tool of ``mcp_change_texts``."""
    if name == CHANGE_OPERATOR:  # about a name: no source, and so no digest
        step = {"action": f"operator_{given['action']}", "name": given["name"]}
        return _ask("", None, [step])
    source = _source(given)
    if name == REMOVE_SOURCE:
        return _ask(source, given[DIGEST], [{"action": "remove"}])
    action = "retire" if name == RETIRE_COLLECTION else "reinstate"
    step = {"action": action, "collection": given["collection"]}
    return _ask(source, given[DIGEST], [step])


def _ask(source: str, digest: str | None, steps: object) -> AppCall:
    values = {ASKED_SOURCE: source or None, DIGEST: digest, STEPS: steps}
    try:
        body = json.dumps(values).encode("ascii")
    except (ValueError, RecursionError):  # over the limits of Python, whose text holds the value
        raise invalid(STEPS) from None
    return AppCall(REQUESTS, _whole, method="POST", body=body, source=source)


def _identity(name: str, given: Mapping[str, Any]) -> AppCall:
    """The request of a tool of ``mcp_identity_texts`` that changes something."""
    if name == DISABLE_IDENTITY:
        return AppCall(f"{_IDENTITY}/disable", _whole, method="POST", body=_body(given, "name"))
    if name == CHANGE_IDENTITY:  # about a name: no source, and so no digest of one
        step = {"action": f"identity_{given['action']}", "name": given["name"]}
        if "expected_digest" in given:
            step["expected_digest"] = given["expected_digest"]
        return _ask("", None, [step])
    kind = _SETS[name]
    body = _body(given, "name", "expected_digest", kind)
    return AppCall(f"{_IDENTITY}/{kind}", _whole, method="PUT", body=body)


def _request(name: str, given: Mapping[str, Any]) -> AppCall:
    """The request about one that was asked for."""
    number: int = given["number"]
    path = f"{REQUESTS}/{number}"
    if name == GET_REQUEST:
        return AppCall(path, _whole, number=number)
    return AppCall(f"{path}/withdraw", _whole, method="POST", body=b"{}", number=number)


def app_call(name: str, arguments: Mapping[str, Any] | None) -> AppCall:
    """The request for the call ``name(arguments)``. :class:`Refused` when nothing may be asked."""
    if name not in SCHEMAS:
        raise Refused(UNKNOWN_TOOL)
    given = {} if arguments is None else arguments
    _checked(name, given)
    if name == LIST_SOURCES:
        state, after = given.get("state"), given.get("after")
        limit = given.get("limit", DEFAULT_LIMIT)
        return AppCall(_SOURCES, lambda body: sources_page(body, state, after, limit))
    if name == GET_SOURCE:
        source = _source(given)
        return AppCall(f"{_SOURCES}/{source}", _whole, source=source)
    if name in _FACTS:
        query = tuple((field, _written(field, value)) for field, value in given.items())
        # No id for the record: nothing of these queries is in a log (M13-20, decision 10).
        return AppCall(_FACTS[name], _whole, query)
    if name == EDIT_SOURCE or name in _NEW or name in _ON_ONE:
        return _write(name, given)
    if name in (DISABLE_IDENTITY, CHANGE_IDENTITY, *_SETS):
        return _identity(name, given)
    if name == TEST_SOURCE:
        return _test(given)
    if name == SET_UP_SOURCE:
        return _set_up(given)
    if name in (CHANGE_OPERATOR, REMOVE_SOURCE, *COLLECTION_TOOLS):
        return _change(name, given)
    if name in (GET_REQUEST, WITHDRAW_REQUEST):
        return _request(name, given)
    if name == GET_METRICS:
        names = given.get("names")
        return AppCall("/metrics", _whole if names is None else lambda body: families(body, names))
    raise Refused(UNKNOWN_TOOL)
