"""What the operator MCP server says of the tools for requests: what is asked for now and carried
out a moment later (``docs/work/M13-29.md`` decision 1) or once a person has confirmed it
(``docs/work/M13-18.md`` decision 1). Under the rules of ``mcp_texts``:
constants alone, that no source, no request and no text of the database is part of.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from brain.operations.mcp_text_parts import (
    DATA,
    ERRORS,
    READING,
    SOURCE,
    number,
    schema,
    text,
    tool,
    writing,
)
from brain.operations.request_body_policy import DEFAULT_LIMIT, MAX_LIMIT, MAX_NUMBER, STATES

TEST_SOURCE: Final = "test_source"
SET_UP_SOURCE: Final = "set_up_source"
LIST_REQUESTS: Final = "list_requests"
GET_REQUEST: Final = "get_request"
WITHDRAW_REQUEST: Final = "withdraw_request"

_LIMIT_TEXT: Final = "At most 10 calls a minute that write, for all clients together."

_TELL: Final = """\
Tell the person the number of the request, and that it is under Requests in the operator console. \
Give no link to it. Nobody but a person at the console can confirm: no tool here can."""

_TEST_SOURCE: Final = f"""\
Ask for a connection test of a source: the platform reads its first items with its credentials and \
stores nothing. The answer is a request with a `number`, never a result: the test runs a moment \
later, one at a time. Look with `get_request` how it went, and do not ask again.

`expected_digest` is the `settings_digest` that `get_source` gave for the settings you looked at. \
Take it from there alone, never from a request. When the settings are changed before the test \
begins, the request ends with `changed`.

The test of a source that no person has confirmed (`unconfirmed`) is `waiting`: a person confirms \
it first, and nothing is done until then. {_TELL}

When a person tests a connection in the console, or confirms a request, a test that nobody had to \
confirm stops with `gave_way`.

After `unavailable`, or a call without an answer, look with `list_requests` whether it was asked \
for before you repeat it. {_LIMIT_TEXT} At most 30 requests in an hour.

{DATA}

{ERRORS}, `not_found` (no such source), `removed`, `changed`, `already_waiting` (`number`: the \
request for a test of this source that is not finished), `too_many_requests` (`retry_after`: \
seconds)."""

_SET_UP_SOURCE: Final = f"""\
Ask for a source to be set up: one to four steps, each at most once and in this order. The answer \
is a request with a `number`, never a result. A person confirms it in the operator console; then \
the steps are carried out, one after the other, and the first that fails ends it. Only a request \
whose one step is `test`, for a source that a person has confirmed, needs nobody. Look with \
`get_request` how it went, and do not ask again.

`steps`:
- `{{"action": "credentials", "fields": [..]}}`: the fields that the settings name as \
`console:<field>`. The person types their values in the console. Never ask the person for a \
credential and never take one: no tool here takes it, and the person never gives it to you.
- `{{"action": "approve", "references": [..]}}`: every name of a credential in the settings, as \
`get_source` shows them.
- `{{"action": "test"}}`, with `sample` and `timeout_seconds` as of `test_source`.
- `{{"action": "enable"}}`: the source is switched on, and syncs.

`expected_digest` is the `settings_digest` that `get_source` gave for the settings you looked at. \
Take it from there alone, never from a request. A request ends with `changed` when the settings \
are others, and with `changed_since` when the source was edited or switched after the person \
confirmed. `not_ready`: a credential is not stored or not approved.

{_TELL}

After `unavailable`, or a call without an answer, look with `list_requests` whether it was asked \
for before you repeat it. {_LIMIT_TEXT} At most 30 requests in an hour.

{DATA}

{ERRORS}, `not_found` (no such source), `removed`, `changed`, `credential_entry_off` \
(credentials cannot be entered here), `already_waiting` (`number`: the request that is not \
finished), `too_many_requests` (`retry_after`: seconds)."""

_LIST_REQUESTS: Final = f"""\
What was asked for and is carried out later, the newest first. For each request: `number`, \
`state`, who asked when, who confirmed or rejected it, the `source` as it is now, `actions`, and \
`failed_code` when it failed.

`state`: `waiting` (for a person), `queued`, `running`, `done`, `failed`, `rejected`, `withdrawn`, \
`expired` (it waited or was queued for too long; nothing was done), `lost` (whatever carried it \
out has stopped, and nobody knows what was done; or it was ended while it was queued, because \
somebody switched off what it is for or who it is done for, and nothing was done).

`next` is null, or the number to give as `before` for the older ones. `waiting` counts all that \
wait for a person now.

{DATA}

{ERRORS}."""

_GET_REQUEST: Final = f"""\
One request with its steps and how each ended. `result.steps` has for each its `outcome` (`done`, \
`failed`, `not_started`, `unknown`), a `code`, and for a connection test the `report`: whether it \
passed, what was counted, and the code of the call that failed. A test takes a few seconds, and up \
to its `timeout_seconds`; a request waits its turn before that. While it is `queued` or `running`, \
look again after some seconds.

`settings_digest` is what the request was asked for with. Never send it: take a digest from \
`get_source`. When a request is `lost`, look with `get_source` what the source is like now, and \
ask anew if it is still wanted.

{DATA}

{ERRORS}, `not_found` (no such request)."""

_WITHDRAW_REQUEST: Final = f"""\
Take back a request that waits for a person and that this server asked for. Nothing of it is done \
then. One that is queued, runs or has ended is `already_decided`: it cannot be taken back. To have \
a request carried out, do not take it back. {_TELL}

{_LIMIT_TEXT}

{DATA}

{ERRORS}, `not_found` (no such request), `already_decided`, `expired`, `not_yours` (somebody else \
asked for it)."""

_NUMBER: Final = "The `number` of the request."


def _names(description: str) -> dict[str, Any]:
    return {"type": "array", "description": description, "items": {"type": "string"}}


def _steps() -> dict[str, Any]:
    step = {
        "type": "object",
        "properties": {
            "action": text("The step.", enum=["credentials", "approve", "test", "enable"]),
            "fields": _names("Of `credentials`: the fields that the person types."),
            "references": _names("Of `approve`: the names of the credentials."),
            "sample": number("Of `test`: how many items to read. Default 5.", 20),
            "timeout_seconds": number("Of `test`: how long it may take. Default 120.", 900),
        },
        "required": ["action"],
        "additionalProperties": False,
    }
    description = "The steps, in the order `credentials`, `approve`, `test`, `enable`."
    return {
        "type": "array",
        "description": description,
        "minItems": 1,
        "maxItems": 4,
        "items": step,
    }


def _one() -> dict[str, Any]:
    return schema(["number"], {"number": number(_NUMBER, MAX_NUMBER)})


SCHEMAS: Final[Mapping[str, Mapping[str, Any]]] = MappingProxyType(
    {
        TEST_SOURCE: schema(
            ["source", "expected_digest"],
            {
                "source": text(SOURCE),
                "expected_digest": text("The `settings_digest` of the source from `get_source`."),
                "sample": number("How many items to read. Default 5.", 20),
                "timeout_seconds": number("How long the test may take. Default 120.", 900),
            },
        ),
        SET_UP_SOURCE: schema(
            ["source", "expected_digest", "steps"],
            {
                "source": text(SOURCE),
                "expected_digest": text("The `settings_digest` of the source from `get_source`."),
                "steps": _steps(),
            },
        ),
        LIST_REQUESTS: schema(
            [],
            {
                "state": text("Only the requests in this state. Default: all.", enum=[*STATES]),
                "before": number("Only older ones than this number, from `next`.", MAX_NUMBER),
                "limit": number(f"How many requests. Default {DEFAULT_LIMIT}.", MAX_LIMIT),
            },
        ),
        GET_REQUEST: _one(),
        WITHDRAW_REQUEST: _one(),
    }
)

TOOLS: Final = (
    tool(
        TEST_SOURCE,
        "Test the connection of a source",
        _TEST_SOURCE,
        SCHEMAS,
        writing(destructive=False, idempotent=False, outside=True),
    ),
    tool(
        SET_UP_SOURCE,
        "Set a source up",
        _SET_UP_SOURCE,
        SCHEMAS,
        writing(destructive=True, idempotent=False, outside=True),
    ),
    tool(LIST_REQUESTS, "List the requests", _LIST_REQUESTS, SCHEMAS, READING),
    tool(GET_REQUEST, "One request", _GET_REQUEST, SCHEMAS, READING),
    tool(
        WITHDRAW_REQUEST,
        "Take a request back",
        _WITHDRAW_REQUEST,
        SCHEMAS,
        writing(destructive=False, idempotent=True),
    ),
)
