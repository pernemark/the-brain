"""The embedding evaluation set: documents with a language and a query language per query (M11-5).

``<set>/set.toml`` holds the documents and the languages; ``<set>/tasks/`` holds M11-1 task
files, read by ``load_tasks``. A closed schema, fixed bounds, fixed refusal text, no value.
"""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final

from brain.core.exact_types import is_exactly
from brain.evaluation import task_fields as fields
from brain.evaluation.task_fields import InvalidTask
from brain.evaluation.tasks import MAX_QUERIES, TaskSet, load_tasks

__all__ = [
    "LANGUAGES",
    "MAX_DOCUMENTS",
    "MAX_DOCUMENT_CHARS",
    "MAX_SET_BYTES",
    "Document",
    "EmbeddingSet",
    "InvalidEmbeddingSet",
    "load_embedding_set",
]

LANGUAGES: Final = ("en", "sv", "nb", "nn", "da", "fi", "is")
MAX_SET_BYTES: Final = 4_194_304
MAX_DOCUMENTS: Final = 2000
MAX_DOCUMENT_CHARS: Final = 8192
ORIGINS: Final = frozenset({"synthetic", "public-corpus"})


class InvalidEmbeddingSet(ValueError):
    """A set the evaluation refuses; the text names a file and a key, never a value."""


@dataclass(frozen=True)
class Document:
    link: str
    language: str
    text: str


@dataclass(frozen=True)
class EmbeddingSet:
    corpus: str
    origin: str
    documents: tuple[Document, ...]
    tasks: TaskSet
    query_languages: Mapping[tuple[str, int], str]
    digest: str


def refuse(where: str, why: str) -> InvalidEmbeddingSet:
    return InvalidEmbeddingSet(f"{where}: {why}")


def _language(value: object, where: str) -> str:
    text = fields.text(value, where, 1, 8)
    if text not in LANGUAGES:
        raise refuse(where, "is not a language of the format")
    return text


def _document(raw: object, where: str) -> Document:
    table = fields.check_keys(raw, where, {"link", "language", "text"}, set())
    body = fields.text(table["text"], f"{where}.text", 1, MAX_DOCUMENT_CHARS, multiline=True)
    fields.not_blank(body, f"{where}.text")
    return Document(
        fields.link(table["link"], f"{where}.link"),
        _language(table["language"], f"{where}.language"),
        body,
    )


def _languages_of(raw: object) -> dict[str, tuple[str, ...]]:
    where = "set.toml: query_languages"
    if not is_exactly(raw, dict):
        raise refuse(where, "must be a table")
    found: dict[str, tuple[str, ...]] = {}
    for key, value in fields.as_mapping(raw).items():
        task_id = fields.pattern(key, where, fields.ID_PATTERN)
        items = fields.table_list(value, f"{where}.{task_id}", 1, MAX_QUERIES)
        found[task_id] = tuple(_language(item, f"{where}.{task_id}") for item in items)
    return found


def _read(directory: Path) -> bytes:
    path = directory / "set.toml"
    if path.is_symlink() or not path.is_file():
        raise refuse("set.toml", "must be a regular file, not a link")
    if not path.resolve().is_relative_to(directory.resolve()):
        raise refuse("set.toml", "leaves the set directory")
    if path.stat().st_size > MAX_SET_BYTES:
        raise refuse("set.toml", f"is larger than {MAX_SET_BYTES} bytes")
    with path.open("rb") as handle:
        data = handle.read(MAX_SET_BYTES + 1)
    if len(data) > MAX_SET_BYTES:
        raise refuse("set.toml", f"is larger than {MAX_SET_BYTES} bytes")
    return data


def _parse(data: bytes) -> dict[str, object]:
    failure = ""
    parsed: dict[str, object] = {}
    try:
        parsed = tomllib.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        failure = "is not UTF-8"
    except tomllib.TOMLDecodeError:
        failure = "is not valid TOML"
    if failure:
        raise refuse("set.toml", failure) from None
    return parsed


def _read_set(data: bytes) -> tuple[str, str, tuple[Document, ...], dict[str, tuple[str, ...]]]:
    name = "set.toml"
    wanted = {"format", "corpus", "origin", "documents", "query_languages"}
    top = fields.check_keys(_parse(data), name, wanted, set())
    fields.bool_free_int(top["format"], f"{name}: format", 1)
    corpus = fields.pattern(top["corpus"], f"{name}: corpus", fields.CORPUS_PATTERN)
    origin = fields.text(top["origin"], f"{name}: origin", 1, 32)
    if origin not in ORIGINS:
        raise refuse(f"{name}: origin", 'must be "synthetic" or "public-corpus"')
    raw = fields.table_list(top["documents"], f"{name}: documents", 1, MAX_DOCUMENTS)
    documents = tuple(_document(item, f"{name}: documents[{i}]") for i, item in enumerate(raw))
    fields.unique([d.link for d in documents], f"{name}: documents")
    return corpus, origin, documents, _languages_of(top["query_languages"])


def _read_checked(
    data: bytes,
) -> tuple[str, str, tuple[Document, ...], dict[str, tuple[str, ...]]]:
    """``_read_set`` with a task-field refusal turned into ours, raised outside the handler."""
    message = ""
    try:
        return _read_set(data)
    except InvalidTask as exc:
        message = str(exc)
    raise InvalidEmbeddingSet(message) from None


def _cross_check(
    corpus: str, documents: tuple[Document, ...], tasks: TaskSet, given: dict[str, tuple[str, ...]]
) -> dict[tuple[str, int], str]:
    if tasks.corpus != corpus:
        raise refuse("tasks", "name another corpus than set.toml")
    known = {t.id: len(t.queries) for t in tasks.tasks}
    if set(given) != set(known):
        raise refuse("set.toml: query_languages", "must name every task and no other")
    links = {d.link for d in documents}
    languages: dict[tuple[str, int], str] = {}
    for task in tasks.tasks:
        if len(given[task.id]) != len(task.queries):
            raise refuse("set.toml: query_languages", "needs one language per query")
        if task.forbidden:
            raise refuse(f"tasks: {task.id}", "forbidden links are not measured here")
        if any(query.filters for query in task.queries):
            raise refuse(f"tasks: {task.id}", "query filters are not applied here")
        if any(entry.link not in links for entry in task.essential):
            raise refuse(f"tasks: {task.id}", "an essential link is not a document of the set")
        for index, language in enumerate(given[task.id]):
            languages[(task.id, index)] = language
    return languages


def load_embedding_set(directory: Path) -> EmbeddingSet:
    """The set in ``directory`` (``set.toml`` and ``tasks/``), or ``InvalidEmbeddingSet``."""
    if not directory.is_dir():
        raise refuse(directory.name, "is not a directory")
    data = _read(directory)
    corpus, origin, documents, given = _read_checked(data)
    tasks = load_tasks(directory / "tasks")
    languages = _cross_check(corpus, documents, tasks, given)
    seed = f"set {hashlib.sha256(data).hexdigest()}\ntasks {tasks.digest}\n"
    return EmbeddingSet(
        corpus,
        origin,
        documents,
        tasks,
        MappingProxyType(languages),
        hashlib.sha256(seed.encode("ascii")).hexdigest(),
    )
