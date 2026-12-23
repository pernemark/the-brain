"""Nothing else tells of a hidden item: no other field, no other request and nothing that is kept
between calls (M08-7 criterion 6, decisions 5 and 6). SYNTHETIC DATA ONLY."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

import brain.search
from brain.search.code_results import CodeHit, CodeLines, CodeResults
from brain.search.combined_results import Piece, SearchHit, SearchResults
from brain.search.document_results import DocumentHit, DocumentResults, Passage
from tests.search.combined_support import Both
from tests.search.leak.oracle import by, variants
from tests.search.leak.world import build

FIELDS: dict[type, list[str]] = {
    SearchResults: ["hits", "more", "partial", "fresh_until"],
    SearchHit: ["facts", "pieces"],
    Piece: ["anchor", "text"],
    DocumentResults: ["hits", "more", "fresh_until"],
    DocumentHit: ["asset", "revision_id", "passages"],
    Passage: ["chunk", "anchors", "snippet"],
    CodeResults: ["hits", "more", "fresh_until"],
    CodeHit: ["asset", "revision_id", "lines"],
    CodeLines: ["start", "end", "text"],
}


@pytest.mark.parametrize("kind", FIELDS)
def test_a_result_has_no_other_field(kind: Any) -> None:
    """No score, count, total, facet, highlight or cursor."""
    assert [one.name for one in fields(kind)] == FIELDS[kind]


def keys(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from keys(inner)


REFUSED = {
    "aggs",
    "aggregations",
    "collapse",
    "explain",
    "highlight",
    "pit",
    "profile",
    "rescore",
    "script_fields",
    "search_after",
    "stats",
    "stored_fields",
    "suggest",
}


@pytest.mark.anyio
async def test_no_request_asks_opensearch_for_more_than_candidates(both: Both) -> None:
    world = await build(both, "both")
    searches = 0
    for name in variants("both"):
        asked = await by(both, name, *world.sources)
        for done in asked.opensearch.exchanges:
            endpoint = done.path.rpartition("/")[2]
            assert endpoint in {"_mapping", "_search", "_mget"}
            if endpoint == "_mapping":
                continue
            assert not REFUSED & set(keys(done.request)), name
            if endpoint == "_mget":
                assert set(done.request) == {"docs"}
                continue
            searches += 1
            assert set(done.request) == {"_source", "query", "size", "sort", "track_total_hits"}
            assert done.request["track_total_hits"] is False
            assert "total" not in done.answer["hits"]
            assert {key for hit in done.answer["hits"]["hits"] for key in hit["_source"]} == {
                "asset_id",
                "chunk",
                "revision_id",
            }
    assert searches > len(variants("both"))


# ---- nothing is kept between calls --------------------------------------------------------------

_MUTABLE = {
    "Counter",
    "DecisionCache",
    "OrderedDict",
    "WeakKeyDictionary",
    "WeakValueDictionary",
    "bytearray",
    "defaultdict",
    "deque",
    "dict",
    "list",
    "set",
}
_CHANGES = {
    "add",
    "append",
    "appendleft",
    "clear",
    "difference_update",
    "discard",
    "extend",
    "extendleft",
    "insert",
    "intersection_update",
    "move_to_end",
    "pop",
    "popitem",
    "popleft",
    "put",
    "remove",
    "setdefault",
    "symmetric_difference_update",
    "update",
}
_CACHING = {"cache", "cached_property", "lru_cache"}


def _name(node: ast.AST) -> str:
    """The last part of a dotted name."""
    if isinstance(node, ast.Subscript | ast.Call):
        return _name(node.value if isinstance(node, ast.Subscript) else node.func)
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _is_container(value: ast.AST | None) -> bool:
    kinds = ast.Dict | ast.List | ast.Set | ast.DictComp | ast.ListComp | ast.SetComp
    return isinstance(value, kinds) or (isinstance(value, ast.Call) and _name(value) in _MUTABLE)


def _containers(body: list[ast.stmt]) -> set[str]:
    """The names that ``body`` itself assigns a mutable container to."""
    found: set[str] = set()
    for statement in body:
        if isinstance(statement, ast.Assign) and _is_container(statement.value):
            found |= {_name(target) for target in statement.targets}
        if isinstance(statement, ast.AnnAssign) and _is_container(statement.value):
            found.add(_name(statement.target))
    return found


def _changed(node: ast.AST) -> Iterator[str]:
    """The names whose value ``node`` changes in place."""
    called = node.func if isinstance(node, ast.Call) else None
    if isinstance(called, ast.Attribute) and called.attr in _CHANGES:
        yield _name(called.value)
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign | ast.Delete):
        targets = node.targets
    elif isinstance(node, ast.AugAssign):
        targets = [node.target]
        yield _name(node.target)
    for target in targets:
        if isinstance(target, ast.Subscript):
            yield _name(target.value)


def kept_between_calls(source: str) -> list[str]:
    """What in a module could keep a value from one call to the next: a caching decorator, a
    rebound global, a mutable default, or a container of the module or of a class that code
    changes."""
    tree = ast.parse(source)
    found: list[str] = []
    containers = _containers(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            found += [f"global {name}" for name in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module == "functools":
            found += [f"functools.{one.name}" for one in node.names if one.name in _CACHING]
        elif isinstance(node, ast.Attribute) and node.attr in _CACHING:
            if _name(node.value) == "functools":
                found.append(f"functools.{node.attr}")
        elif isinstance(node, ast.ClassDef):
            containers |= _containers(node.body)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            found += [
                f"@{_name(one)}" for one in node.decorator_list if "cache" in _name(one).lower()
            ]
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            defaults = [*node.args.defaults, *node.args.kw_defaults]
            found += ["mutable default" for one in defaults if _is_container(one)]
    found += [
        f"changes {name}"
        for node in ast.walk(tree)
        for name in _changed(node)
        if name in containers
    ]
    return found


def test_no_module_of_the_search_keeps_anything() -> None:
    modules = sorted(Path(brain.search.__path__[0]).rglob("*.py"))
    assert len(modules) > 25
    assert {one.name: kept_between_calls(one.read_text()) for one in modules} == {
        one.name: [] for one in modules
    }


@pytest.mark.parametrize(
    "source",
    [
        "import functools\n@functools.lru_cache(maxsize=9)\ndef found(text): ...",
        "from functools import cache as kept\n@kept\ndef found(text): ...",
        "@cached(TTLCache(9, 9))\nasync def found(text): ...",
        "_FOUND = {}\ndef keep(key, value):\n    _FOUND[key] = value",
        "_FOUND: dict[str, str] = {}\ndef keep(key, value):\n    _FOUND.setdefault(key, value)",
        "_FOUND = OrderedDict()\nasync def drop(key):\n    del _FOUND[key]",
        "_FOUND = []\ndef keep(value):\n    _FOUND.append(value)",
        "_SEEN = set()\ndef keep(value):\n    global _SEEN\n    _SEEN = _SEEN | {value}",
        "class Client:\n    found = {}\n    def keep(self, k, v):\n        self.found[k] = v",
        "def search(text, _found={}): ...",
        "_CACHE = DecisionCache(60)\ndef keep(key):\n    _CACHE.put(key)",
    ],
)
def test_the_check_finds_what_keeps_a_value(source: str) -> None:
    assert kept_between_calls(source) != []


def test_the_check_accepts_constants_and_local_containers() -> None:
    source = "_WORDS = {'one': 1}\n_NAMES = ['a']\ndef found(text):\n    kept = {}\n"
    assert kept_between_calls(source + "    kept[text] = _WORDS\n    return kept") == []
