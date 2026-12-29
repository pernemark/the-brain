"""A recorded benchmark run and its one JSON form (replay: a run can be scored again)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Final

from brain.core.exact_types import is_exactly
from brain.evaluation.tasks import MAX_QUERIES, MAX_TASKS

HIT_LIMIT: Final = 10
MAX_LINK_LENGTH: Final = 2048
MAX_MILLIS: Final = 86_400_000
RUN_FORMAT: Final = 1
_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_DIGEST: Final = re.compile(r"[0-9a-f]{64}")


class InvalidRun(ValueError):
    """A recorded run or a scoring input the harness refuses; fixed text, no value."""


@dataclass(frozen=True)
class RecordedQuery:
    task: str
    index: int
    links: tuple[str, ...]
    millis: int
    failed: bool
    error: str | None = None


@dataclass(frozen=True)
class RecordedRun:
    corpus: str
    task_set_digest: str
    queries: tuple[RecordedQuery, ...]
    format: int = RUN_FORMAT
    # ``(task, index, error)`` of the queries that failed after the run: a hit that did not open.
    unopened: tuple[tuple[str, int, str], ...] = ()


def error_name(name: str) -> str:
    """A class name safe to record; anything else is recorded as ``Error``."""
    return name if _NAME.fullmatch(name) else "Error"


def dump_run(run: RecordedRun) -> bytes:
    body = {
        "format": run.format,
        "corpus": run.corpus,
        "task_set_digest": run.task_set_digest,
        "queries": [
            {
                "task": q.task,
                "index": q.index,
                "links": list(q.links),
                "millis": q.millis,
                "failed": q.failed,
                "error": q.error,
            }
            for q in run.queries
        ],
    }
    if run.unopened:
        body["unopened"] = [{"task": t, "index": i, "error": e} for t, i, e in run.unopened]
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _refuse(why: str) -> InvalidRun:
    return InvalidRun(f"recorded run: {why}")


def _keys(table: object, keys: tuple[str, ...], where: str) -> dict[str, object]:
    if not is_exactly(table, dict):
        raise _refuse(f"{where} must be an object")
    assert isinstance(table, dict)
    if set(table) != set(keys):
        raise _refuse(f"{where} has a missing or unknown key")
    return table


def _str(value: object, where: str, limit: int, rule: re.Pattern[str] | None = None) -> str:
    if not is_exactly(value, str):
        raise _refuse(f"{where} must be a string")
    assert isinstance(value, str)
    if not 1 <= len(value) <= limit or (rule is not None and rule.fullmatch(value) is None):
        raise _refuse(f"{where} is not in the form the format defines")
    return value


def _int(value: object, where: str, low: int, high: int) -> int:
    if not is_exactly(value, int):
        raise _refuse(f"{where} must be an integer")
    assert isinstance(value, int)
    if not low <= value <= high:
        raise _refuse(f"{where} is out of range")
    return value


def _query(raw: object) -> RecordedQuery:
    table = _keys(raw, ("task", "index", "links", "millis", "failed", "error"), "a query")
    links = table["links"]
    if not is_exactly(links, list):
        raise _refuse("links must be an array")
    assert isinstance(links, list)
    if len(links) > HIT_LIMIT:
        raise _refuse("a query holds more than the hit limit")
    failed = table["failed"]
    if not is_exactly(failed, bool):
        raise _refuse("failed must be a boolean")
    error = table["error"]
    if error is not None:
        error = _str(error, "error", 64, _NAME)
    if (error is not None) != bool(failed) or (failed and links):
        raise _refuse("error and failed disagree")
    return RecordedQuery(
        task=_str(table["task"], "task", 64),
        index=_int(table["index"], "index", 0, MAX_QUERIES - 1),
        links=tuple(_str(link, "a link", MAX_LINK_LENGTH) for link in links),
        millis=_int(table["millis"], "millis", 0, MAX_MILLIS),
        failed=bool(failed),
        error=error,
    )


def _unopened(raw: object, asked: set[tuple[str, int]]) -> tuple[tuple[str, int, str], ...]:
    if not is_exactly(raw, list):
        raise _refuse("unopened must be an array")
    assert isinstance(raw, list)
    made: dict[tuple[str, int], str] = {}
    for item in raw:
        table = _keys(item, ("task", "index", "error"), "an unopened query")
        key = (_str(table["task"], "task", 64), _int(table["index"], "index", 0, MAX_QUERIES - 1))
        if key not in asked or key in made:
            raise _refuse("unopened names a query that the run does not hold, or one twice")
        made[key] = _str(table["error"], "error", 64, _NAME)
    return tuple((task, index, error) for (task, index), error in made.items())


def load_run(data: bytes) -> RecordedRun:
    try:
        body = json.loads(data.decode("utf-8"))
        broken = False
    except (UnicodeDecodeError, ValueError, RecursionError):
        broken = True
    if broken:
        raise _refuse("is not valid JSON") from None
    keys: tuple[str, ...] = ("format", "corpus", "task_set_digest", "queries")
    if isinstance(body, dict) and "unopened" in body:
        keys += ("unopened",)
    top = _keys(body, keys, "the run")
    if _int(top["format"], "format", 1, 1) != RUN_FORMAT:
        raise _refuse("unknown format")
    queries = top["queries"]
    if not is_exactly(queries, list):
        raise _refuse("queries must be an array")
    assert isinstance(queries, list)
    if len(queries) > MAX_TASKS * MAX_QUERIES:
        raise _refuse("holds more queries than a task set can")
    made = tuple(_query(item) for item in queries)
    return RecordedRun(
        unopened=_unopened(top.get("unopened", []), {(q.task, q.index) for q in made}),
        corpus=_str(top["corpus"], "corpus", 64),
        task_set_digest=_str(top["task_set_digest"], "task_set_digest", 64, _DIGEST),
        queries=made,
    )
