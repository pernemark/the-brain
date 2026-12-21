"""M09-11 criterion 8: one ``DecisionCache`` shared across subjects, scopes, windows, condition
changes and revisions gives what a new cache gives. Fixed clock, no sleep; SYNTHETIC graphs.

No response cache exists: an AST check over ``src/brain/relationships/``.
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import brain.relationships
from brain.core.catalog import evidence
from brain.permissions.decision_cache import CacheKey, DecisionCache
from brain.permissions.permission_policy import Decision, Freshness
from tests.relationships.leak.cases import build_case
from tests.relationships.leak.graph_corpus import (
    FRESHNESS,
    OLGA,
    READERS,
    SAM,
    Graph,
    full_text,
    leaks,
    link,
    public_view,
    url,
)
from tests.relationships.support import AConn, Doc, new_enabled_source, new_revision

PACKAGE = Path(brain.relationships.__file__).parent


class Shared(DecisionCache):
    """A ``DecisionCache`` that counts its hits, so each test can show the cache was used.

    ``DecisionCache`` defines ``__len__``: an empty one is falsy. ``Graph.call`` therefore takes
    a given cache with an ``is None`` test; the assertions on ``len`` and ``hits`` below fail if
    a shared cache is ever replaced by a new one.
    """

    def __init__(self) -> None:
        super().__init__(max_seconds=3600)
        self.hits = 0

    def get(self, key: CacheKey, now: datetime) -> Decision | None:
        found = super().get(key, now)
        self.hits += found is not None
        return found


def shared() -> Shared:
    return Shared()


@pytest.mark.anyio
@pytest.mark.parametrize("first", ["olga", "sam"])
async def test_across_subjects(aconn: AConn, first: str) -> None:
    case = await build_case(aconn, "evidence_only_out", "revoked", 2)
    await case.switch_on()  # H is granted to OTHERS only: olga sees it, sam does not
    graph, root = case.graph, case.root.asset_id
    subjects = {"olga": OLGA, "sam": SAM}
    order = [first, "sam" if first == "olga" else "olga"]
    cache = shared()
    for name in order:
        subject = subjects[name]
        scope = graph.scope(subject=subject)
        warm = await graph.call(root, subject=subject, scope=scope, cache=cache)
        assert len(cache) > 0
        fresh = await graph.call(root, subject=subject, scope=scope)
        assert public_view(warm) == public_view(fresh)
    hits = cache.hits
    sam = await graph.call(root, cache=cache)
    assert cache.hits > hits  # the repeated subject is answered from the shared cache
    assert leaks(full_text(sam), graph.part.all_canaries(), await graph.hidden_ids()) == []


@pytest.mark.anyio
@pytest.mark.parametrize("first", ["wide", "narrow"])
async def test_across_scopes(aconn: AConn, first: str) -> None:
    case = await build_case(aconn, "evidence_only_out", "out_of_scope", 1)
    graph, root = case.graph, case.root.asset_id
    scopes = {"wide": case.scope_off, "narrow": case.scope_on}
    cache = shared()
    results = {}
    for name in [first, "narrow" if first == "wide" else "wide"]:
        warm = await graph.call(root, scope=scopes[name], cache=cache)
        assert len(cache) > 0
        assert public_view(warm) == public_view(await graph.call(root, scope=scopes[name]))
        results[name] = warm
    assert public_view(results["wide"]) != public_view(results["narrow"])
    hits = cache.hits
    again = await graph.call(root, scope=scopes[first], cache=cache)
    assert cache.hits > hits
    assert public_view(again) == public_view(results[first])


@pytest.mark.anyio
async def test_across_windows(aconn: AConn) -> None:
    graph = Graph(aconn)
    graph.sources = [await new_enabled_source(aconn)]
    source = graph.sources[0]
    root, a = await graph.doc(source, "root"), await graph.doc(source, "a")
    h = await graph.doc(source, "h", hidden_hop=1, grant=None)
    await evidence.record(aconn, h.asset_id, "known", [READERS], graph.now - timedelta(hours=2))
    graph.say(h, link(root, url("w"), a))
    await graph.flush()
    long, short = FRESHNESS, Freshness(3600)
    cache = shared()
    first = await graph.call(root.asset_id, cache=cache, freshness=long)
    assert len(cache) > 0
    second = await graph.call(root.asset_id, cache=cache, freshness=short)
    assert len(first.edges) == 1
    assert second.edges == ()
    assert public_view(second) == public_view(await graph.call(root.asset_id, freshness=short))
    assert public_view(first) == public_view(await graph.call(root.asset_id, freshness=long))
    hits = cache.hits
    again = await graph.call(root.asset_id, cache=cache, freshness=long)
    assert cache.hits > hits
    assert public_view(again) == public_view(first)


@pytest.mark.anyio
@pytest.mark.parametrize("hop", [1, 2, 3])
@pytest.mark.parametrize("condition", ["revoked", "deleted", "disabled"])
async def test_a_change_between_two_calls_with_one_cache(
    aconn: AConn, condition: str, hop: int
) -> None:
    """D13: the second call, on the same cache, equals the differential ``out2``."""
    case = await build_case(aconn, "evidence_only_out", condition, hop)
    graph, root = case.graph, case.root.asset_id
    cache = shared()
    before = await graph.call(root, scope=case.scope_off, cache=cache)
    assert len(cache) > 0
    await case.switch_on()
    after = await graph.call(root, scope=case.scope_on, cache=cache)
    assert cache.hits > 0  # the unchanged assets are answered from the shared cache
    await case.remove()
    removed = await graph.call(root, scope=case.scope_on)
    assert public_view(after) == public_view(removed)
    assert public_view(before) != public_view(after)
    assert leaks(full_text(after), graph.part.all_canaries(), await graph.hidden_ids()) == []


async def _chain(graph: Graph) -> tuple[Doc, Doc, Doc]:
    """root -> a (evidence on e), a -> b (evidence on a)."""
    source = graph.sources[0]
    root, a, b, e = [await graph.doc(source, name) for name in ("root", "a", "b", "e")]
    graph.say(e, link(root, url("a"), a))
    graph.say(a, link(a, url("b"), b))
    await graph.flush()
    return root, a, e


@pytest.mark.anyio
@pytest.mark.parametrize("moved", ["evidence", "endpoint-failed", "endpoint-fetched"])
async def test_a_new_revision_between_two_calls(aconn: AConn, moved: str) -> None:
    graph = Graph(aconn)
    graph.sources = [await new_enabled_source(aconn)]
    root, a, e = await _chain(graph)
    cache = shared()
    first = await graph.call(root.asset_id, cache=cache)
    assert len(first.edges) == 2
    assert len(cache) > 0
    if moved == "evidence":
        await new_revision(aconn, e.asset_id)
    else:
        status = moved.removeprefix("endpoint-")
        revision = await new_revision(aconn, a.asset_id, status=status)
    second = await graph.call(root.asset_id, cache=cache)
    assert cache.hits > 0
    assert public_view(second) == public_view(await graph.call(root.asset_id))
    if moved == "evidence":
        assert second.edges == ()  # the row at e's old revision is not shown
    elif moved == "endpoint-failed":
        (edge,) = second.edges
        assert edge.object_asset_id is None
        assert str(a.asset_id) not in full_text(second)
    else:
        assert [n.current_revision_id for n in second.nodes if n.id == a.asset_id] == [revision]


# ---- no response cache ----------------------------------------------------------------------

_MUTATORS = {
    "append",
    "extend",
    "add",
    "update",
    "setdefault",
    "pop",
    "popitem",
    "clear",
    "insert",
    "remove",
    "discard",
    "move_to_end",
    "__setitem__",
}
_MEMOISERS = {"cache", "lru_cache", "cached_property"}
_MUTABLE_CALLS = {"dict", "list", "set", "OrderedDict", "defaultdict", "deque"}


def _mutable_globals(tree: ast.Module) -> set[str]:
    names = set()
    for node in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        mutable = isinstance(
            value, ast.Dict | ast.List | ast.Set | ast.DictComp | ast.ListComp | ast.SetComp
        )
        if isinstance(value, ast.Call):
            func = value.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            mutable = name in _MUTABLE_CALLS
        if mutable:
            names |= {t.id for t in targets if isinstance(t, ast.Name)}
    return names


def _mutated_in_functions(tree: ast.Module, names: set[str]) -> list[str]:
    found = []
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for node in ast.walk(func):
            if isinstance(node, ast.Global):
                found += [n for n in node.names if n in names]
            mutating = (isinstance(node, ast.Attribute) and node.attr in _MUTATORS) or (
                isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store | ast.Del)
            )
            target = getattr(node, "value", None)
            if mutating and isinstance(target, ast.Name) and target.id in names:
                found.append(target.id)
    return found


def _memoisers(tree: ast.Module) -> list[str]:
    """``functools.cache``, ``lru_cache`` or ``cached_property``, imported or used as decorators."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "functools":
            found += [a.name for a in node.names if a.name in _MEMOISERS]
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", "")
                found += [name] if name in _MEMOISERS else []
    return found


def test_no_response_cache_in_the_package() -> None:
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text())
        assert _memoisers(tree) == [], path.name
        assert _mutated_in_functions(tree, _mutable_globals(tree)) == [], path.name
        built = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "DecisionCache"
        ]
        assert built == [], path.name  # a cache is only ever passed in


def test_the_cache_is_only_passed_through() -> None:
    tree = ast.parse((PACKAGE / "traversal.py").read_text())
    (related,) = [
        n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "related"
    ]
    (cache,) = [a for a in related.args.kwonlyargs if a.arg == "cache"]
    assert ast.unparse(cache.annotation) == "DecisionCache | None"  # type: ignore[arg-type]
