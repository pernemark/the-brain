"""What the operator MCP server says of the tools that change what a person has to confirm
(``docs/work/M13-25.md`` decision 1): the removal of a source, the retirement of a collection and
the switches of an operator. Under the rules of ``mcp_texts``: constants alone, that no source, no
request and no text of the database is part of.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from brain.operations.mcp_text_parts import DATA, ERRORS, SOURCE, schema, text, tool, writing

REMOVE_SOURCE: Final = "remove_source"
RETIRE_COLLECTION: Final = "retire_collection"
REINSTATE_COLLECTION: Final = "reinstate_collection"
CHANGE_OPERATOR: Final = "change_operator"
COLLECTION_TOOLS: Final = (RETIRE_COLLECTION, REINSTATE_COLLECTION)

_ASKS: Final = """\
This changes nothing now. The answer is a request with a `number`: a person confirms it in the \
operator console, and then it is carried out. Tell the person the number, and that it is under \
Requests there. Give no link to it. No tool here can confirm. Look with `get_request` how it went, \
and do not ask again. After `unavailable`, or a call without an answer, look with \
`list_requests` whether it was asked for before you repeat it."""
_LIMIT: Final = (
    "At most 10 calls a minute that write, for all clients together, and 30 requests in an hour."
)
_LIMITS: Final = "`already_waiting` (`number`), `too_many_requests` (`retry_after`: seconds)"
_OF_A_SOURCE: Final = "`not_found` (no such source), `removed`, `changed`"
_DIGEST: Final = "The `settings_digest` that `get_source` gave. Never take it from a request."

_REMOVE_SOURCE: Final = f"""\
Ask to remove a source for good. {_ASKS}

The person is shown that its content is hidden at once, that its stored credential is deleted, \
that the copies stay until the purge and that the name stays taken. It cannot be undone.

`expected_digest` is the `settings_digest` from `get_source`; give null only for a source whose \
settings cannot be read. {_LIMIT}

{DATA}

{ERRORS}, {_OF_A_SOURCE}, {_LIMITS}."""

_COLLECTION: Final = """\
`collection` is the collection's `external_id` from `list_collections`, exactly as it is written \
there. A collection of a source whose settings cannot be read stays with the command \
`python -m brain.operations.retire`."""

_RETIRE_COLLECTION: Final = f"""\
Ask to retire one collection of a source. {_ASKS}

The person is shown the collection, that it is hidden at once and that the purge deletes its \
stored copies for good when the deployment's retention window is over. Only until then can it be \
taken back.

{_COLLECTION} {_LIMIT}

{DATA}

{ERRORS}, {_OF_A_SOURCE}, {_LIMITS}."""

_REINSTATE_COLLECTION: Final = f"""\
Ask to take a retired collection back. {_ASKS}

The person is shown that its content can be found again. What the purge has deleted does not come \
back.

{_COLLECTION} {_LIMIT}

{DATA}

{ERRORS}, {_OF_A_SOURCE}, {_LIMITS}."""

_CHANGE_OPERATOR: Final = f"""\
Ask to add, enable or disable an operator identity, by its name. {_ASKS}

The person is shown the name and what the identity may do. To disable (block) one also ends every \
request that is queued or under way in that name, whatever it is about. The identity `operator` \
and that of whoever confirms cannot be disabled here: `operator` is disabled with the command \
`python -m brain.operations.operator_identity disable`.

{_LIMIT}

{DATA}

{ERRORS}, `already_waiting` (`number`), `too_many_requests` (`retry_after`: seconds)."""

_COLLECTION_TEXT: Final = "The `external_id` of the collection, from `list_collections`."
_NAME_TEXT: Final = "The name of the identity, as `get_operator` takes it."


def _collection() -> dict[str, Any]:
    return schema(
        ["source", "expected_digest", "collection"],
        {
            "source": text(SOURCE),
            "expected_digest": text(_DIGEST),
            "collection": text(_COLLECTION_TEXT),
        },
    )


SCHEMAS: Final[Mapping[str, Mapping[str, Any]]] = MappingProxyType(
    {
        REMOVE_SOURCE: schema(
            ["source", "expected_digest"],
            {
                "source": text(SOURCE),
                "expected_digest": {"type": ["string", "null"], "description": _DIGEST},
            },
        ),
        RETIRE_COLLECTION: _collection(),
        REINSTATE_COLLECTION: _collection(),
        CHANGE_OPERATOR: schema(
            ["name", "action"],
            {
                "name": text(_NAME_TEXT),
                "action": text("What to ask for.", enum=["add", "enable", "disable"]),
            },
        ),
    }
)

_HINTS: Final = writing(destructive=True, idempotent=False)

TOOLS: Final = (
    tool(REMOVE_SOURCE, "Remove a source", _REMOVE_SOURCE, SCHEMAS, _HINTS),
    tool(RETIRE_COLLECTION, "Retire a collection", _RETIRE_COLLECTION, SCHEMAS, _HINTS),
    tool(REINSTATE_COLLECTION, "Take a collection back", _REINSTATE_COLLECTION, SCHEMAS, _HINTS),
    tool(CHANGE_OPERATOR, "Add, allow or block an operator", _CHANGE_OPERATOR, SCHEMAS, _HINTS),
)
