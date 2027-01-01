"""What the operator MCP server says of the tools for the index, the purge and the content store
(``docs/work/M13-33.md`` decision 1): each is one request with one step. Under the rules of
``mcp_texts``: constants alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final

from brain.operations.mcp_text_parts import DATA, ERRORS, SOURCE, schema, text, tool, writing

REINDEX_SOURCE: Final = "reindex_source"
CHECK_INDEX: Final = "check_index"
COUNT_PURGE: Final = "count_purge"
COUNT_REVISIONS: Final = "count_revisions"
REMOVE_REVISIONS: Final = "remove_revisions"
CHECK_CONTENT_STORE: Final = "check_content_store"
ENSURE_BUCKET: Final = "ensure_bucket"
REBUILD_INDEX: Final = "rebuild_index"
PURGE: Final = "purge"
REPAIR_CONTENT_STORE: Final = "repair_content_store"
JOB_TOOLS: Final = (
    *(REINDEX_SOURCE, CHECK_INDEX, COUNT_PURGE, CHECK_CONTENT_STORE, ENSURE_BUCKET),
    *(REBUILD_INDEX, PURGE, REPAIR_CONTENT_STORE, COUNT_REVISIONS, REMOVE_REVISIONS),
)
"""Each but ``reindex_source`` has the name of its action."""

_LIMIT_TEXT: Final = "At most 10 calls a minute that write, for all clients together."
_ANSWER: Final = (
    "The answer is a request with a `number`, never a result. Look with `get_request` how it "
    "went, and do not ask again."
)
_PERSON: Final = (
    "A person confirms it in the operator console, and nothing is done until then. Tell the "
    "person the number of the request, and that it is under Requests in the console. Give no "
    "link to it. No tool here can confirm."
)
_NO_WORKER: Final = (
    "It stays `queued` while no worker runs, and ends as `expired` after 24 hours: then nothing "
    "was done, and somebody has to look at the worker."
)
_NO_RUNNER: Final = (
    "It stays `queued` while the process `request-runner` does not run, and ends as `expired` "
    "after 24 hours: then nothing was done, and a person has to look at the deployment."
)
_REFUSALS: Final = (
    "`already_waiting` (`number`: the request like it that is not finished), `too_many_requests` "
    "(`retry_after`: seconds)"
)

_REINDEX: Final = f"""\
Ask for a source to be indexed anew from what is stored; nothing is fetched. {_ANSWER} It is \
`done` when the job is queued, not when the source is indexed. It ends with `busy` while an \
earlier reindex of the source has not ended, and asking again does not make that one faster; with \
`source_off` when the source is switched off. {_NO_WORKER} {_LIMIT_TEXT}

{DATA}

{ERRORS}, `not_found` (no such source), `removed`, {_REFUSALS}."""

_CHECK_INDEX: Final = f"""\
Ask for the search index to be compared with what is stored. {_ANSWER} The report has the \
`state` (`ok`, `no_index`, `stale`, `pending` or `count`) and numbers. {_NO_WORKER} {_LIMIT_TEXT}

{DATA}

{ERRORS}, {_REFUSALS}."""

_COUNT_PURGE: Final = f"""\
Ask for a count of what a purge would remove for good now; nothing is removed. {_ANSWER} The \
report has the retention window in seconds and the numbers. A `purge` can be confirmed only with \
a count of the last 24 hours. {_NO_RUNNER} {_LIMIT_TEXT}

{DATA}

{ERRORS}, {_REFUSALS}."""

_ITEM: Final = "The external id of the item, as the source names it."
_COUNT_REVISIONS: Final = f"""\
Ask for a list of the earlier revisions of one item whose text is still stored; nothing is \
removed. {_ANSWER} The report has, for at most 100 of them, the `id`, the `source_revision`, when \
it was fetched, the size, its `state` and `shared`: how many other places hold the same bytes; \
`more` that are not shown, and the `digest` of the list. No title and no text. {_NO_RUNNER} \
{_LIMIT_TEXT}

{DATA}

{ERRORS}, {_REFUSALS}."""

_REMOVE_REVISIONS: Final = f"""\
Ask for the stored copies of named earlier revisions of one item, or of all of them, to be removed \
for good: the text, what was made of it, and the possibility to read it. It cannot be undone. The \
current revision is never removed. The same bytes in another item or in the current revision stay \
readable there. It reaches neither the source and its history, nor the Git mirror, backups or old \
versions of the bucket, nor whoever has read the text: a password that was in a file must be \
changed. A person can confirm it only while a `count_revisions` of the last 24 hours has the \
`expected_digest` that you give: ask for that first. {_ANSWER} {_PERSON}

{_NO_RUNNER} {_LIMIT_TEXT}

{DATA}

{ERRORS}, `too_many_requests` (`retry_after`: seconds)."""

_CHECK_STORE: Final = f"""\
Ask for the records of the stored files to be compared with the bucket; nothing is changed. \
{_ANSWER} The report has the numbers of objects and records that do not match, and what a repair \
would refuse without being allowed. {_NO_RUNNER} {_LIMIT_TEXT}

{DATA}

{ERRORS}, {_REFUSALS}."""

_ENSURE_BUCKET: Final = f"""\
Ask for the bucket of the stored files to be made when it is not there. {_ANSWER} {_NO_RUNNER} \
{_LIMIT_TEXT}

{DATA}

{ERRORS}, {_REFUSALS}."""

_REBUILD: Final = f"""\
Ask for the whole search index to be built anew from what is stored. It can take hours, and with \
an embedding service every text is embedded again. The search goes on with the old index; what is \
new or changed is not found until it ends. {_ANSWER} {_PERSON}

{_NO_WORKER} {_LIMIT_TEXT}

{DATA}

{ERRORS}, `too_many_requests` (`retry_after`: seconds)."""

_PURGE: Final = f"""\
Ask for the stored copies of what was deleted, retired or removed longer ago than the retention \
window to be removed for good. It cannot be undone. A person can confirm it only while a count of \
the last 24 hours says what it would remove: ask for `count_purge` first. {_ANSWER} {_PERSON}

{_NO_RUNNER} {_LIMIT_TEXT}

{DATA}

{ERRORS}, `too_many_requests` (`retry_after`: seconds)."""

_REPAIR: Final = f"""\
Ask for the records of the stored files to be changed to match the bucket: records of missing \
objects are deleted, and objects without a record get one, so that the next purge deletes for \
good those that nothing refers to. Check first with `check_content_store`, and read its report, \
before you ask. Both arguments are needed. When more is missing or unknown than the platform's \
own limit and the argument for it is false, nothing is changed and the request ends with \
`refused`. {_ANSWER} {_PERSON}

{_NO_RUNNER} {_LIMIT_TEXT}

{DATA}

{ERRORS}, `too_many_requests` (`retry_after`: seconds)."""


def _seconds(description: str, least: int, most: int, *, or_null: bool = False) -> dict[str, Any]:
    kind: str | list[str] = ["integer", "null"] if or_null else "integer"
    return {"type": kind, "description": description, "minimum": least, "maximum": most}


def _flag(description: str) -> dict[str, Any]:
    return {"type": "boolean", "description": description}


SCHEMAS: Final[Mapping[str, Mapping[str, Any]]] = MappingProxyType(
    {
        REINDEX_SOURCE: schema(["source"], {"source": text(SOURCE)}),
        CHECK_INDEX: schema([], {}),
        COUNT_PURGE: schema([], {}),
        COUNT_REVISIONS: schema(["source", "item"], {"source": text(SOURCE), "item": text(_ITEM)}),
        REMOVE_REVISIONS: schema(
            ["source", "item", "revisions", "expected_digest"],
            {
                "source": text(SOURCE),
                "item": text(_ITEM),
                "revisions": {
                    "type": ["array", "null"],
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 100,
                    "description": "The ids to remove, from the count; null: all earlier ones.",
                },
                "expected_digest": text("The `digest` of the count."),
            },
        ),
        CHECK_CONTENT_STORE: schema([], {}),
        ENSURE_BUCKET: schema([], {}),
        REBUILD_INDEX: schema(
            [],
            {
                "lock_wait_seconds": _seconds(
                    "How long to wait for the index jobs to stop. Default 600.", 1, 86_400
                ),
                "grace_seconds": _seconds(
                    "How long the old index stays for searches under way. Default, and null: "
                    "four search time-outs.",
                    0,
                    3_600,
                    or_null=True,
                ),
            },
        ),
        PURGE: schema([], {}),
        REPAIR_CONTENT_STORE: schema(
            ["allow_missing", "allow_unknown"],
            {
                "allow_missing": _flag("Delete the records of missing objects, however many."),
                "allow_unknown": _flag("Take in unknown objects, however many."),
            },
        ),
    }
)

_ASKED: Final = writing(destructive=False, idempotent=True)
_CONFIRMED: Final = writing(destructive=True, idempotent=False)

TOOLS: Final = tuple(
    tool(name, title, description, SCHEMAS, hints)
    for name, title, description, hints in (
        (REINDEX_SOURCE, "Index a source anew", _REINDEX, _ASKED),
        (CHECK_INDEX, "Check the search index", _CHECK_INDEX, _ASKED),
        (COUNT_PURGE, "Count what a purge removes", _COUNT_PURGE, _ASKED),
        (COUNT_REVISIONS, "Count earlier revisions", _COUNT_REVISIONS, _ASKED),
        (REMOVE_REVISIONS, "Remove earlier revisions", _REMOVE_REVISIONS, _CONFIRMED),
        (CHECK_CONTENT_STORE, "Check the content store", _CHECK_STORE, _ASKED),
        (ENSURE_BUCKET, "Make the bucket", _ENSURE_BUCKET, _ASKED),
        (REBUILD_INDEX, "Build the index anew", _REBUILD, _CONFIRMED),
        (PURGE, "Purge for good", _PURGE, _CONFIRMED),
        (REPAIR_CONTENT_STORE, "Repair the content store", _REPAIR, _CONFIRMED),
    )
)
