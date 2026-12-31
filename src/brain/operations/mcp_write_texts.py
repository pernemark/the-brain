"""What the operator MCP server says of the tools that write at once, and of ``check_source``
(``docs/work/M13-17.md`` decision 1). Under the rules of ``mcp_texts``: constants alone, that no
source and no text of the database is part of. ``KINDS`` in ``operator_tools_policy`` is what
decides; a test holds the hints here against it.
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
    schema,
    text,
    tool,
    writing,
)

CHECK_SOURCE: Final = "check_source"
ADD_SOURCE: Final = "add_source"
EDIT_SOURCE: Final = "edit_source"
DISABLE_SOURCE: Final = "disable_source"
SYNC_SOURCE: Final = "sync_source"
UNAPPROVE_SOURCE: Final = "unapprove_source"

EXAMPLES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "confluence": '{"base_url": "https://wiki.example.org", "token_ref": "console:token", '
        '"spaces": [{"key": "EXAMPLE"}]}',
        "files": '{"backend": "local", "root": "/srv/example-share", '
        '"base_url": "https://files.example.org/share/"}',
        "github": '{"api_url": "https://github.example.org/api/v3", "token_ref": "console:token", '
        '"anonymous_public": false, "organisations": [{"login": "example-org", "id": 1}]}',
        "confluencecloud": '{"base_url": "https://site.example.org", "account": "bot@example.org", '
        '"token_ref": "console:token", "spaces": [{"key": "EXAMPLE"}]}',
        "jira": '{"base_url": "https://issues.example.org", "token_ref": "console:token", '
        '"projects": [{"key": "EXAMPLE"}]}',
        "jiracloud": '{"base_url": "https://site.example.org", "account": "bot@example.org", '
        '"token_ref": "console:token", "projects": [{"key": "EXAMPLE"}]}',
        "web": '{"seeds": [{"url": "https://docs.example.org/"}]}',
    }
)
"""One for each connector type (``tests/operations/test_mcp_write_calc.py`` parses them)."""

_AT_ONCE: Final = "This is carried out at once, without a person."
_RULE: Final = (
    "What nobody has confirmed yet, you may change; what a person has confirmed is changed only "
    "once a person has confirmed the change in the operator console."
)
_NO_SECRET: Final = (
    "Never put a password, a token or any other secret into an argument. For a credential give a "
    "name under a key that ends in `_ref`: `console:<field>` (`console:token`), whose value a "
    "person then enters in the operator console."
)
_NO_ANSWER: Final = "After `unavailable`, or a call without an answer, nobody knows whether it was"
_LOOK_FIRST: Final = f"{_NO_ANSWER} done: look with `get_source` before you repeat it."
_ENDS: Final = "This also ends every request in the queue or under way that would"
_CALL_AGAIN: Final = f"{_NO_ANSWER} done, or those requests ended: call this again."
_WHOLE: Final = "Answers the source as `get_source` does, with its new `settings_digest`."
_LIMIT: Final = "At most 10 calls a minute that write, for all clients together."
_NOT_THERE: Final = "`not_found` (no such source), `removed`"

_NEW_NAME: Final = """\
In a new name everything has to be seen: no control or format character, none that \
shows nothing, only single blanks between words, and Unicode NFC; else it is `invalid`."""

_CHECK_SOURCE: Final = f"""\
Check settings without storing anything: what `add_source` would refuse is refused here too, and \
for the name of a source that is there it checks a change of that one. It changes nothing. Answers \
`exists`, `references` (the names of the credentials), `warnings`, and `review`: from where the \
platform would read, who would see the content, and who else uses the credentials.

It does not see whether the connector accepts the settings: only a connection test shows that, \
which a person does in the operator console, or `test_source` once a person has confirmed the \
settings. Nor does it say that a change of a source that is there goes through at once: when a \
person has confirmed its settings, `edit_source` asks that person. Settings over 128 KiB \
are always `too_large`, also those of a source that is there. {_NEW_NAME}

{_NO_SECRET}

{DATA}

{ERRORS}, `name_taken`, `too_large` (settings over 64 KiB as the database writes them), \
`too_many_drafts` (20 sources wait for a person)."""

_ADD_SOURCE: Final = f"""\
Add a source. {_AT_ONCE} It is stored switched off and `unconfirmed`: nothing is read from it \
until a person has looked at its settings in the operator console, entered its credentials and \
switched it on. Its name is taken for good, also after a removal. {_NEW_NAME}

{_NO_SECRET}

{_NO_ANSWER} added: look with `list_sources` before you repeat it.

{_WHOLE} {_LIMIT} At most 30 sources in an hour.

{DATA}

{ERRORS}, `name_taken`, `too_large` (settings over 64 KiB as the database writes them), \
`too_many_drafts` (20 sources wait for a person: ask one to confirm or remove them in the \
operator console)."""

_EDIT_SOURCE: Final = f"""\
Replace the settings and both schedules of a source. {_RULE} So while the source is `unconfirmed` \
they are replaced at once. Else nothing changes now: the answer is a request with a `number`, also \
when the source is off or its approval was taken away. Tell the person the number, and that it is \
under Requests in the operator console; look with `get_request` how it went, and do not ask again. \
The person is shown the changes line by line and the review of the new settings. Once carried out \
the approval is outdated, so the next request is `set_up_source`. The schedules alone are changed \
at once whoever has confirmed the settings, unless these are over 128 KiB: give `settings` exactly \
as `get_source` shows them. A schedule that you give as null is taken away.

`expected_digest` is the `settings_digest` of the settings that you looked at. After `changed` \
somebody else was faster: read the source again.

{_NO_SECRET}

{_LOOK_FIRST}

At once: {_WHOLE[0].lower()}{_WHOLE[1:]} {_LIMIT}

{DATA}

{ERRORS}, {_NOT_THERE}, `changed`, `already_waiting` (`number`: the request for this source that \
waits), `too_many_requests` (`retry_after`: seconds), `too_large` (settings over 64 KiB as the \
database writes them)."""

_DISABLE_SOURCE: Final = f"""\
Switch a source off, whoever has confirmed it: nobody finds its content any more, and it is not \
read. {_AT_ONCE} Nothing is deleted. Only a person switches it on again, in the operator console. \
A source that is off stays off, and that is no error. {_ENDS} switch it on.

{_CALL_AGAIN} None of the limits of the other tools holds it back.

Answers `now` and `source` with `id`, `name` and `state` alone, also for a source whose settings \
cannot be read: `get_source` has the rest.

{DATA}

{ERRORS}, {_NOT_THERE}."""

_SYNC_SOURCE: Final = f"""\
Queue a sync of a source that is on. {_AT_ONCE} `queued` is false when one waits already, which is \
no error. The worker runs it: `get_source` shows it among the runs.

{_LOOK_FIRST} {_LIMIT}

{DATA}

{ERRORS}, {_NOT_THERE}, `not_on` (the source is switched off)."""

_UNAPPROVE_SOURCE: Final = f"""\
Take away the approval of a source's credentials: from the next job on its connector gets none of \
them. {_AT_ONCE} The stored values stay. Only a person approves again, in the operator console. It \
does not make the settings changeable. A source without an approval stays so, and that is no \
error. {_ENDS} approve its credentials.

{_CALL_AGAIN} For a source whose settings cannot be read it is `unavailable` each time, also when \
all is done: call this once more, and then ask a person.

{_WHOLE} {_LIMIT}

{DATA}

{ERRORS}, {_NOT_THERE}."""

_NAME: Final = "The name of the source, in the operator's words. It cannot be changed later."
_TYPE: Final = "One of the platform's connector types: " + ", ".join(f"`{e}`" for e in EXAMPLES)
_SETTINGS: Final = (
    "The settings of the connector. "
    + "; ".join(f"for `{kind}`: `{example}`" for kind, example in EXAMPLES.items())
    + "."
)
_CRON: Final = "with five fields in UTC (`0 * * * *`), or null for none."


def _settings() -> dict[str, Any]:
    return {"type": "object", "description": _SETTINGS}


def _schedules() -> dict[str, Any]:
    kinds = ["string", "null"]
    return {
        "schedule": {"type": kinds, "description": f"When to sync: cron {_CRON}"},
        "reconcile_schedule": {
            "type": kinds,
            "description": f"When to compare everything, permissions too: cron {_CRON} Without one "
            "items are hidden once what is known of their permissions is too old.",
        },
    }


def _new() -> dict[str, Any]:
    return schema(
        ["name", "connector_type", "settings"],
        {
            "name": text(_NAME),
            "connector_type": text(f"{_TYPE}."),
            "settings": _settings(),
            **_schedules(),
        },
    )


def _one() -> dict[str, Any]:
    return schema(["source"], {"source": text(SOURCE)})


SCHEMAS: Final[Mapping[str, Mapping[str, Any]]] = MappingProxyType(
    {
        CHECK_SOURCE: _new(),
        ADD_SOURCE: _new(),
        EDIT_SOURCE: schema(
            ["source", "expected_digest", "settings", "schedule", "reconcile_schedule"],
            {
                "source": text(SOURCE),
                "expected_digest": text("The `settings_digest` of the source as you read it."),
                "settings": _settings(),
                **_schedules(),
            },
        ),
        DISABLE_SOURCE: _one(),
        SYNC_SOURCE: _one(),
        UNAPPROVE_SOURCE: _one(),
    }
)

_AGAIN: Final = writing(destructive=False, idempotent=True)
_OVER: Final = writing(destructive=True, idempotent=True)
_ONE_MORE: Final = writing(destructive=False, idempotent=False)

TOOLS: Final = (
    tool(CHECK_SOURCE, "Check settings", _CHECK_SOURCE, SCHEMAS, READING),
    tool(ADD_SOURCE, "Add a source", _ADD_SOURCE, SCHEMAS, _ONE_MORE),
    tool(EDIT_SOURCE, "Change a source", _EDIT_SOURCE, SCHEMAS, _OVER),
    tool(DISABLE_SOURCE, "Switch a source off", _DISABLE_SOURCE, SCHEMAS, _AGAIN),
    tool(SYNC_SOURCE, "Sync a source now", _SYNC_SOURCE, SCHEMAS, _AGAIN),
    tool(UNAPPROVE_SOURCE, "Take an approval away", _UNAPPROVE_SOURCE, SCHEMAS, _AGAIN),
)
