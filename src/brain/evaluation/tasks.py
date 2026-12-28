"""The benchmark task format and its loader (spec section 7, 8; M11-1).

One TOML file per task, a closed schema, fixed bounds, and a digest of the file's bytes.
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from brain.evaluation import task_fields as fields
from brain.evaluation.task_fields import SOURCE_TYPES, InvalidTask

__all__ = [
    "SOURCE_TYPES",
    "Essential",
    "Forbidden",
    "InvalidTask",
    "Query",
    "Task",
    "TaskSet",
    "load_tasks",
    "parse_task",
]

MAX_QUERIES: Final = 20
MAX_ESSENTIAL: Final = 50
MAX_FORBIDDEN: Final = 50
MAX_TASKS: Final = 1000
MAX_FILE_BYTES: Final = 262_144
ORIGINS: Final = frozenset({"synthetic", "public-corpus"})


@dataclass(frozen=True)
class Query:
    text: str
    filters: tuple[tuple[str, str | tuple[str, ...]], ...]
    task: str  # the task id and the query's position: how a replay finds its record
    index: int

    def filter_map(self) -> dict[str, str | list[str]]:
        """The filters as given, for the retriever."""
        return {k: (v if isinstance(v, str) else list(v)) for k, v in self.filters}


@dataclass(frozen=True)
class Essential:
    link: str
    source_type: str
    marked_by: str
    note: str | None = None


@dataclass(frozen=True)
class Forbidden:
    link: str
    note: str | None = None


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    origin: str
    corpus: str
    caller: str
    work_item: str
    queries: tuple[Query, ...]
    essential: tuple[Essential, ...]
    forbidden: tuple[Forbidden, ...]
    digest: str


@dataclass(frozen=True)
class TaskSet:
    corpus: str
    tasks: tuple[Task, ...]
    digest: str


def _query(raw: object, where: str, task: str, index: int) -> Query:
    table = fields.check_keys(raw, where, {"text"}, {"filters"})
    text = fields.not_blank(fields.text(table["text"], f"{where}.text", 1, 1000), f"{where}.text")
    given = fields.filters(table["filters"], f"{where}.filters") if "filters" in table else {}
    return Query(text, tuple(given.items()), task, index)


def _note(table: dict[str, object], where: str) -> str | None:
    if "note" not in table:
        return None
    return fields.text(table["note"], f"{where}.note", 0, 500, multiline=True)


def _essential(raw: object, where: str) -> Essential:
    table = fields.check_keys(raw, where, {"link", "source_type", "marked_by"}, {"note"})
    kind = fields.text(table["source_type"], f"{where}.source_type", 1, 32)
    if kind not in SOURCE_TYPES:
        raise fields.refuse(f"{where}.source_type", "is not a source type of spec section 3")
    return Essential(
        fields.link(table["link"], f"{where}.link"),
        kind,
        fields.text(table["marked_by"], f"{where}.marked_by", 1, 64),
        _note(table, where),
    )


def _forbidden(raw: object, where: str) -> Forbidden:
    table = fields.check_keys(raw, where, {"link"}, {"note"})
    return Forbidden(fields.link(table["link"], f"{where}.link"), _note(table, where))


def parse_task(data: dict[str, object], name: str, digest: str) -> Task:
    """A task from parsed TOML; ``name`` is the file name (its stem must equal the id)."""
    top = fields.check_keys(
        data,
        name,
        {"format", "id", "title", "origin", "corpus", "caller", "work_item"} | {"queries"},
        {"essential", "forbidden"},
    )
    fields.bool_free_int(top["format"], f"{name}: format", 1)
    task_id = fields.pattern(top["id"], f"{name}: id", fields.ID_PATTERN)
    if name != f"{task_id}.toml":
        raise fields.refuse(name, "the id must equal the file name's stem")
    origin = fields.text(top["origin"], f"{name}: origin", 1, 32)
    if origin not in ORIGINS:
        raise fields.refuse(f"{name}: origin", 'must be "synthetic" or "public-corpus"')
    tables = fields.table_list
    raw_queries = tables(top["queries"], f"{name}: queries", 1, MAX_QUERIES)
    raw_forbidden = tables(top.get("forbidden", []), f"{name}: forbidden", 0, MAX_FORBIDDEN)
    # A task whose right answer is nothing names no essential source, and then what is forbidden.
    fewest = 0 if raw_forbidden else 1
    raw_essential = tables(top.get("essential", []), f"{name}: essential", fewest, MAX_ESSENTIAL)
    queries = tuple(
        _query(item, f"{name}: queries[{i}]", task_id, i) for i, item in enumerate(raw_queries)
    )
    essential = tuple(
        _essential(item, f"{name}: essential[{i}]") for i, item in enumerate(raw_essential)
    )
    forbidden = tuple(
        _forbidden(item, f"{name}: forbidden[{i}]") for i, item in enumerate(raw_forbidden)
    )
    fields.unique([e.link for e in essential], f"{name}: essential")
    fields.unique([f.link for f in forbidden], f"{name}: forbidden")
    if {e.link for e in essential} & {f.link for f in forbidden}:
        raise fields.refuse(name, "a link is both essential and forbidden")
    return Task(
        id=task_id,
        title=fields.text(top["title"], f"{name}: title", 1, 200),
        origin=origin,
        corpus=fields.pattern(top["corpus"], f"{name}: corpus", fields.CORPUS_PATTERN),
        caller=fields.pattern(top["caller"], f"{name}: caller", fields.CALLER_PATTERN),
        work_item=fields.text(top["work_item"], f"{name}: work_item", 1, 4000, multiline=True),
        queries=queries,
        essential=essential,
        forbidden=forbidden,
        digest=digest,
    )


def _read(path: Path, root: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise fields.refuse(path.name, "must be a regular file, not a link")
    if not path.resolve().is_relative_to(root):
        raise fields.refuse(path.name, "leaves the task directory")
    with path.open("rb") as handle:
        data = handle.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise fields.refuse(path.name, f"is larger than {MAX_FILE_BYTES} bytes")
    return data


def _load_one(path: Path, root: Path) -> Task:
    if path.is_file() and not path.is_symlink() and path.stat().st_size > MAX_FILE_BYTES:
        raise fields.refuse(path.name, f"is larger than {MAX_FILE_BYTES} bytes")
    data = _read(path, root)
    try:
        parsed = tomllib.loads(data.decode("utf-8"))
        failure = ""
    except UnicodeDecodeError:
        failure = "is not UTF-8"
    except tomllib.TOMLDecodeError:
        failure = "is not valid TOML"
    if failure:
        raise fields.refuse(path.name, failure) from None
    return parse_task(parsed, path.name, hashlib.sha256(data).hexdigest())


def load_tasks(directory: Path) -> TaskSet:
    """Every ``*.toml`` directly in ``directory``, sorted by name, as one task set."""
    if not directory.is_dir():
        raise fields.refuse(directory.name, "is not a directory")
    root = directory.resolve()
    paths = sorted(p for p in directory.iterdir() if p.name.endswith(".toml"))
    if not paths:
        raise fields.refuse(directory.name, "holds no task file")
    if len(paths) > MAX_TASKS:
        raise fields.refuse(directory.name, f"holds more than {MAX_TASKS} task files")
    tasks = tuple(sorted((_load_one(p, root) for p in paths), key=lambda t: t.id))
    if len({t.id for t in tasks}) != len(tasks):
        raise fields.refuse(directory.name, "two files hold one task id")
    if len({t.corpus for t in tasks}) != 1:
        raise fields.refuse(directory.name, "tasks name more than one corpus")
    lines = "".join(f"{t.id} {t.digest}\n" for t in tasks)
    return TaskSet(tasks[0].corpus, tasks, hashlib.sha256(lines.encode("ascii")).hexdigest())
