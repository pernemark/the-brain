"""What the operator MCP server says of the tools for the service identities that read content
(``docs/work/M12-85.md``). Under the rules of ``mcp_texts``: constants alone, that no identity, no
source and no text of the database is part of.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from brain.operations.mcp_text_parts import (
    DATA,
    ERRORS,
    READING,
    schema,
    text,
    tool,
    writing,
)

LIST_IDENTITIES: Final = "list_service_identities"
GET_IDENTITY: Final = "get_service_identity"
DISABLE_IDENTITY: Final = "disable_service_identity"
SET_IDENTITY_SOURCES: Final = "set_identity_sources"
SET_IDENTITY_PRINCIPALS: Final = "set_identity_principals"
CHANGE_IDENTITY: Final = "change_service_identity"
IDENTITY_TOOLS: Final = (
    *(LIST_IDENTITIES, GET_IDENTITY, DISABLE_IDENTITY),
    *(SET_IDENTITY_SOURCES, SET_IDENTITY_PRINCIPALS, CHANGE_IDENTITY),
)

_LIMIT: Final = "At most 10 calls a minute that write, for all clients together."
_TELL: Final = """\
The answer is then a request with a `number` and nothing is changed: a person confirms it under \
Requests in the operator console. Tell the person the number and give no link to it. No tool here \
can confirm. Look with `get_request` how it went, and do not ask again. After `unavailable`, or a \
call without an answer, look with `list_requests` whether it was asked for before you repeat it. \
At most 30 requests in an hour."""
_DIGEST: Final = "The `digest` that `get_service_identity` gave. Never take it from a request."

_LIST: Final = f"""\
The service identities: the callers that read content through the platform, and the operators. For \
each: `name`, `state` (`enabled`, `disabled`), how many `principals` and `sources` it holds, and \
`operator`: true for an operator's name, which no tool here changes.

{DATA}

{ERRORS}."""

_GET: Final = f"""\
One service identity: `state`, `operator`, the number of its `principals` (they can be addresses \
of people, and no tool gives them), its `sources` by name with `state` (`on`, `off`, `removed`), \
and the `digest` of what it holds.

{DATA}

{ERRORS}, `not_found` (no such identity)."""

_DISABLE: Final = f"""\
Switch a reading service identity off at once: it reads nothing from the next request on. Requests \
that would switch it on or give it more are ended.

This is carried out at once, without a person. After `unavailable`, or a call without an answer, \
nobody knows whether it was done: call this again.

Errors: `not_ended`: it is not known to be off; send it again. {_LIMIT}

{DATA}

{ERRORS}, `not_found` (no such identity)."""


def _set(kind: str, what: str) -> str:
    return f"""\
Replace the {kind} of a reading service identity with exactly those that you give: {what} None \
given means none, never all. Sending only some of what it holds takes the rest away at once, and \
the answer says how many were `removed`. **Anything that gives it something that it does not hold, \
also together with taking something away, waits for a person.** {_TELL}

A set that takes something away, or changes nothing, also ends the requests that a person has \
confirmed and that would widen the identity, as far as they are not carried out yet.

The {kind} may be as many as fit 256 KiB of JSON with the name and the digest: about 6,000 \
{kind} of 40 characters. A larger set is `too_large` and nothing is changed; a person makes it \
with the command `python -m brain.operations.service_identity`. The one exception: a call whose \
body is over 320 KiB is answered 413 `too_large` before any tool is known, so write names plainly, \
not as `\\u` escapes.

`expected_digest` is the `digest` from `get_service_identity`. After `changed`, read it again. \
`not_ended`: it is written, but requests that would undo that were not ended; read the identity \
and send the set again. After `unavailable`, or a call without an answer, nobody knows whether it \
was written or asked for: look with `get_service_identity` and `list_requests` before you repeat \
it. {_LIMIT}

{DATA}

{ERRORS}, `not_found` (no such identity), `removed` (a source), `changed`, `too_large` (the \
set), `already_waiting` (`number`), `too_many_requests` (`retry_after`: seconds)."""


_CHANGE: Final = f"""\
Ask to add a reading service identity, or to switch one on. An added one is switched off and \
holds nothing. `enable` needs `expected_digest`, the `digest` from `get_service_identity`: the \
person is shown what the identity would read, and it is switched on only if that is still so. \
Nothing is changed now. {_TELL}

An identity can sign in only with a token in the deployment's file of callers' tokens, which a \
person writes: no tool here does.

{_LIMIT}

{DATA}

{ERRORS}, `changed`, `already_waiting` (`number`), `too_many_requests` (`retry_after`: \
seconds)."""


def _values(description: str) -> dict[str, Any]:
    return {
        "type": "array",
        "description": description,
        "minItems": 0,
        "items": {"type": "string"},
    }


_NAME: Final = "The exact name of the service identity."


def _set_schema(kind: str, description: str) -> dict[str, Any]:
    return schema(
        ["name", "expected_digest", kind],
        {"name": text(_NAME), "expected_digest": text(_DIGEST), kind: _values(description)},
    )


SCHEMAS: Final[Mapping[str, Mapping[str, Any]]] = MappingProxyType(
    {
        LIST_IDENTITIES: schema([], {}),
        GET_IDENTITY: schema(["name"], {"name": text(_NAME)}),
        DISABLE_IDENTITY: schema(["name"], {"name": text(_NAME)}),
        SET_IDENTITY_SOURCES: _set_schema(
            "sources", "The exact names of all sources that it is to read."
        ),
        SET_IDENTITY_PRINCIPALS: _set_schema(
            "principals", "All principals that it is to hold, as the sources name them."
        ),
        CHANGE_IDENTITY: schema(
            ["name", "action"],
            {
                "name": text(_NAME),
                "action": text("What to ask for.", enum=["add", "enable"]),
                "expected_digest": text(f"For `enable`. {_DIGEST}"),
            },
        ),
    }
)

TOOLS: Final = (
    tool(LIST_IDENTITIES, "List the service identities", _LIST, SCHEMAS, READING),
    tool(GET_IDENTITY, "One service identity", _GET, SCHEMAS, READING),
    tool(
        DISABLE_IDENTITY,
        "Switch a service identity off",
        _DISABLE,
        SCHEMAS,
        writing(destructive=True, idempotent=True),
    ),
    tool(
        SET_IDENTITY_SOURCES,
        "Set the sources of a service identity",
        _set("sources", "the names of sources."),
        SCHEMAS,
        writing(destructive=True, idempotent=False),
    ),
    tool(
        SET_IDENTITY_PRINCIPALS,
        "Set the principals of a service identity",
        _set("principals", "principals as the sources name them."),
        SCHEMAS,
        writing(destructive=True, idempotent=False),
    ),
    tool(
        CHANGE_IDENTITY,
        "Add or switch on a service identity",
        _CHANGE,
        SCHEMAS,
        writing(destructive=True, idempotent=False),
    ),
)
