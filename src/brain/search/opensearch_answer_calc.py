"""Reading what OpenSearch answers (pure: no I/O). Errors have fixed text and hold nothing of an
answer (``brain.search.search_errors``).
"""

from __future__ import annotations

import json
from typing import Any, Final

from brain.search import bulk_calc
from brain.search.search_errors import (
    IndexBlocked,
    IndexOvertaken,
    IndexRejected,
    IndexUnavailable,
    SearchError,
)

_MISSING_DOC: Final = "document_missing_exception"
_CONFLICT: Final = "version_conflict_engine_exception"
_MISSING_INDEX: Final = "index_not_found_exception"
# The answer, with status 500, to an alias request that would leave an alias two write indexes.
_SECOND_WRITE_INDEX: Final = "illegal_state_exception"
# What a node answers while it blocks writes: of a nearly full disk, or set by an administrator.
_BLOCKED: Final = ("index_create_block_exception", "cluster_block_exception")


def parse(content: bytes) -> dict[str, Any]:
    """The object that ``content`` holds; ``IndexRejected`` for anything else."""
    try:
        value = json.loads(content)
    except (ValueError, RecursionError):  # the error holds the content: dropped, never chained
        value = None
    if type(value) is not dict:
        raise IndexRejected
    return value


def lenient(content: bytes) -> dict[str, Any]:
    """The same for the body of a refusal, which may hold anything: then an empty object."""
    try:
        return parse(content)
    except IndexRejected:
        return {}


def error_type(answer: dict[str, Any]) -> object:
    error = answer.get("error")
    return error.get("type") if isinstance(error, dict) else None


def refusal(answer: dict[str, Any]) -> type[IndexRejected]:
    """The error for ``answer``, or one item of a bulk answer, that refuses a request: by its type
    alone, never by the status (``docs/work/M12-87.md``)."""
    return IndexBlocked if error_type(answer) in _BLOCKED else IndexRejected


def alias_error(status: int, content: bytes, leaving: str | None) -> type[SearchError] | None:
    """What an alias request came to; ``None`` when it was carried out, or when the index that it
    was to delete, ``leaving``, is not there. A ``200`` that does not say it was acknowledged is
    no answer: the request can still be carried out."""
    answer = lenient(content)
    if status == 200:
        return None if answer.get("acknowledged") is True else IndexUnavailable
    kind = error_type(answer)
    if status == 500 and kind != _SECOND_WRITE_INDEX:
        return IndexUnavailable
    if leaving is not None and status == 404 and kind == _MISSING_INDEX:
        return None if answer["error"].get("index") == leaving else IndexRejected
    return refusal(answer)


def all_shards(status: int, answer: dict[str, Any]) -> None:
    shards = answer.get("_shards")
    if status != 200 or not isinstance(shards, dict) or shards.get("failed") != 0:
        raise IndexRejected


def missing_ids(actions: list[bulk_calc.Action], answer: dict[str, Any]) -> set[str]:
    """The ids an ``update`` found no document for. ``IndexOvertaken`` for a document that another
    call has written since. ``IndexBlocked`` when every other error is that the node takes no
    writes; any other item error is ``IndexRejected``."""
    items = answer.get("items")
    if type(items) is not list or len(items) != len(actions):
        raise IndexRejected
    missing: set[str] = set()
    blocked = False
    for action, item in zip(actions, items, strict=True):
        result = item.get(action.verb) if isinstance(item, dict) else None
        if not isinstance(result, dict) or type(status := result.get("status")) is not int:
            raise IndexRejected
        if action.verb == "update" and status == 404 and error_type(result) == _MISSING_DOC:
            missing.add(action.doc_id)
        elif status == 409 and error_type(result) == _CONFLICT:
            raise IndexOvertaken
        elif refusal(result) is IndexBlocked:
            blocked = True  # the other items are still looked at: another reason does not pass
        elif "error" in result or not (
            200 <= status < 300 or (action.verb == "delete" and status == 404)
        ):
            raise IndexRejected
    if blocked:
        raise IndexBlocked
    return missing
