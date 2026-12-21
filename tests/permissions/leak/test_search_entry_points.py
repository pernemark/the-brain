"""Search entry points (M08-2 criterion 11): no module outside ``brain.permissions`` and
``brain.testing`` reaches the rule, the decisions or the reference match itself.

Search code narrows candidates with ``index_terms_policy.query_filter`` and keeps hits only through
``hit_verification.verify_hits``; it never calls ``permission_policy.decide``, the evaluator's
decisions, ``matches`` or ``terms_for``. The parser is ``tests.test_architecture``'s (``modules``,
``imports_of``, ``dynamic_target``, ``build_tree``), imported, never copied. Tests are not scanned.
No service is needed.

A follow-up moves this rule into ``tests/test_architecture.py`` (lane ``core``) for every package.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.test_architecture import (
    SRC_ROOT,
    Violation,
    build_tree,
    dynamic_target,
    imports_of,
    modules,
    package_of,
    resolve_from,
    under,
)

PERMISSIONS = "brain.permissions"
ALLOWED_PACKAGES = ("permissions", "testing")
# The names that decide, or stand for a decision, per module.
FORBIDDEN: dict[str, frozenset[str]] = {
    "brain.permissions.permission_policy": frozenset(
        {"decide", "remaining", "invisible", "VISIBLE", "AssetFacts", "Decision"}
    ),
    "brain.permissions.evaluator": frozenset({"decide", "visible", "visible_until", "facts_for"}),
    "brain.permissions.index_terms_policy": frozenset({"matches", "terms_for"}),
    "brain.permissions.decision_cache": frozenset({"key_for"}),
}
FORBIDDEN_ATTRIBUTES = frozenset(
    {"decide", "visible", "visible_until", "facts_for", "matches", "terms_for", "remaining"}
)
CALLER_PACKAGES = ("search", "api", "mcp", "relationships", "operations")


def bindings(tree: ast.AST, package: str) -> dict[str, str]:
    """Each name an import binds (relative imports resolved), mapped to its dotted name."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                bound[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom):
            base = resolve_from(package, node.level, node.module)
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{base}.{alias.name}"
    return bound


def dotted(node: ast.expr, bound: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return bound.get(node.id)
    if isinstance(node, ast.Attribute):
        base = dotted(node.value, bound)
        return None if base is None else f"{base}.{node.attr}"
    return None


def forbidden_import(name: str) -> bool:
    module, _, attribute = name.rpartition(".")
    names = FORBIDDEN.get(module)
    return names is not None and (attribute in names or attribute == "*")


def check_search_entry_points(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if path.relative_to(root).parts[0] in ALLOWED_PACKAGES:
            continue

        def add(line: int, detail: str, shown: str = shown) -> None:
            found.append(Violation(shown, line, "search-entry-points", detail))

        package = package_of(root, path)
        for ref in imports_of(tree, package):
            if ref.name is not None and forbidden_import(ref.name):
                add(ref.line, f"imports {ref.name}")
        bound = bindings(tree, package)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_ATTRIBUTES:
                base = dotted(node.value, bound)
                if base is not None and under(base, PERMISSIONS):
                    add(node.lineno, f"uses {base}.{node.attr}")
            elif isinstance(node, ast.Call):
                is_dynamic, literal = dynamic_target(node)
                if is_dynamic and (literal is None or under(literal, PERMISSIONS)):
                    add(node.lineno, f"dynamic import of {literal or 'a computed name'}")
                elif (
                    isinstance(node.func, ast.Name)
                    and node.func.id == "getattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value in FORBIDDEN_ATTRIBUTES
                ):
                    base = dotted(node.args[0], bound)
                    if base is not None and under(base, PERMISSIONS):
                        add(node.lineno, f"getattr {base} {node.args[1].value}")
    return found


FLAGGED = {
    "policy decide": "from brain.permissions.permission_policy import decide\n",
    "policy remaining": "from brain.permissions.permission_policy import remaining\n",
    "policy invisible": "from brain.permissions.permission_policy import invisible\n",
    "policy VISIBLE": "from brain.permissions.permission_policy import VISIBLE\n",
    "policy AssetFacts": "from brain.permissions.permission_policy import AssetFacts\n",
    "policy Decision": "from brain.permissions.permission_policy import Decision\n",
    "policy decide aliased": "from brain.permissions.permission_policy import decide as allowed\n",
    "policy star": "from brain.permissions.permission_policy import *\n",
    "evaluator decide": "from brain.permissions.evaluator import decide\n",
    "evaluator visible": "from brain.permissions.evaluator import visible\n",
    "evaluator visible_until": "from brain.permissions.evaluator import visible_until\n",
    "evaluator facts_for": "from brain.permissions.evaluator import facts_for\n",
    "terms matches": "from brain.permissions.index_terms_policy import matches\n",
    "terms terms_for": "from brain.permissions.index_terms_policy import terms_for\n",
    "cache key_for": "from brain.permissions.decision_cache import key_for\n",
    "module attribute decide": (
        "from brain.permissions import permission_policy\n\n"
        "def f(*a, **k):\n    return permission_policy.decide(*a, **k)\n"
    ),
    "module attribute remaining": (
        "from brain.permissions import permission_policy as p\n\nr = p.remaining\n"
    ),
    "evaluator attribute visible": (
        "from brain.permissions import evaluator\n\n"
        "async def f(*a, **k):\n    return await evaluator.visible(*a, **k)\n"
    ),
    "evaluator attribute visible_until": (
        "from brain.permissions import evaluator as ev\n\nv = ev.visible_until\n"
    ),
    "evaluator attribute facts_for": (
        "import brain.permissions.evaluator as ev\n\nf = ev.facts_for\n"
    ),
    "evaluator attribute decide": (
        "from brain.permissions import evaluator\n\nd = evaluator.decide\n"
    ),
    "terms attribute matches": (
        "from brain.permissions import index_terms_policy\n\nm = index_terms_policy.matches\n"
    ),
    "terms attribute terms_for": (
        "from brain.permissions import index_terms_policy as t\n\nm = t.terms_for\n"
    ),
    "package attribute": "from brain import permissions\n\nd = permissions.evaluator.decide\n",
    "dotted attribute": (
        "import brain.permissions.evaluator\n\nd = brain.permissions.evaluator.visible\n"
    ),
    "relative import": "from ..permissions.permission_policy import decide\n",
    "relative module attribute": "from ..permissions import evaluator\n\nd = evaluator.decide\n",
    "getattr": "from brain.permissions import evaluator\n\nd = getattr(evaluator, 'decide')\n",
    "dynamic import": (
        "import importlib\n\nm = importlib.import_module('brain.permissions.permission_policy')\n"
    ),
    "dynamic dunder import": "m = __import__('brain.permissions.evaluator')\n",
    "dynamic computed import": (
        "import importlib\n\ndef load(name):\n    return importlib.import_module(name)\n"
    ),
}

ALLOWED = {
    "freshness": "from brain.permissions.permission_policy import Freshness\n",
    "entitlement": (
        "from brain.permissions import evaluator\n\n"
        "async def f(conn, subject):\n    return await evaluator.user_entitlement(conn, subject)\n"
    ),
    "surfaces": (
        "from brain.permissions import hit_verification, index_terms, views\n\n"
        "async def f(conn, s, sc, hits, fr):\n"
        "    return await hit_verification.verify_hits(conn, s, sc, hits, freshness=fr)\n"
    ),
    "query filter": (
        "from brain.permissions.index_terms_policy import query_filter, QueryFilter, IndexTerms,"
        " FIELD_TERMS\n"
    ),
    "own attribute of the same name": (
        "class Search:\n    def visible(self):\n        return self.matches\n"
    ),
}


@pytest.mark.parametrize("package", CALLER_PACKAGES)
@pytest.mark.parametrize("case", sorted(FLAGGED))
def test_every_flagged_form_is_flagged(tmp_path: Path, package: str, case: str) -> None:
    root = build_tree(
        tmp_path, {f"{package}/__init__.py": "", f"{package}/caller.py": FLAGGED[case]}
    )
    found = check_search_entry_points(root)
    assert found, case
    assert {v.path for v in found} == {f"brain/{package}/caller.py"}


@pytest.mark.parametrize("package", CALLER_PACKAGES)
@pytest.mark.parametrize("case", sorted(ALLOWED))
def test_every_allowed_form_passes(tmp_path: Path, package: str, case: str) -> None:
    root = build_tree(
        tmp_path, {f"{package}/__init__.py": "", f"{package}/caller.py": ALLOWED[case]}
    )
    assert check_search_entry_points(root) == []


@pytest.mark.parametrize("package", ALLOWED_PACKAGES)
def test_permissions_and_testing_are_not_scanned(tmp_path: Path, package: str) -> None:
    root = build_tree(
        tmp_path,
        {f"{package}/__init__.py": "", f"{package}/inside.py": FLAGGED["policy decide"]},
    )
    assert check_search_entry_points(root) == []


def test_the_real_tree_has_no_violation() -> None:
    found = check_search_entry_points(SRC_ROOT)
    assert not found, "\n" + "\n".join(str(v) for v in found)


def test_the_real_tree_is_scanned() -> None:
    scanned = [path for path, _, _ in modules(SRC_ROOT)]
    assert any(path.parts[-2:] == ("api", "run_identity.py") for path in scanned)
