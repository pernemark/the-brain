"""M09-2 criterion 10 and M09-10 criterion 9: no content in the package, no access decision in
the store, and only named public symbols of ``brain.permissions`` in the traversal modules."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import brain.relationships

PACKAGE = Path(brain.relationships.__file__).parent
SOURCES = sorted(PACKAGE.glob("*.py"))
CONTENT_COLUMNS = re.compile(r"\b(title|path|canonical_url|current_evidence_id)\b")
STORE_MODULES = (
    "__init__.py",
    "vocabulary_policy.py",
    "claims.py",
    "conflict_calc.py",
    "errors.py",
    "store.py",
    "store_rows.py",
    "store_reads.py",
)
TRAVERSAL_MODULES = ("traversal.py", "graph_calc.py", "related_types.py")
INFERENCE_MODULES = (
    "infer_job.py",
    "co_reference.py",
    "embedding_inference.py",
    "inference_store.py",
    "inference_calc.py",
)
# The only names of ``brain.permissions`` the traversal modules may import, each by name.
ALLOWED = {
    "brain.permissions.hit_verification": frozenset({"Hit", "verify_hits", "MAX_HITS"}),
    "brain.permissions.views": frozenset({"VisibleAsset"}),
    "brain.permissions.decision_cache": frozenset({"DecisionCache"}),
    "brain.permissions.permission_policy": frozenset({"Freshness"}),
    "brain.permissions.scope_policy": frozenset({"EffectiveScope", "answers_for"}),
}


def imported(text: str) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names += [node.module or "", *(a.name for a in node.names)]
    return names


def permission_imports(text: str) -> list[str]:
    """Each violation of the traversal import rule in ``text``."""
    found: list[str] = []
    bound: set[str] = set()
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            # A module of brain.permissions is never imported as a module.
            found += [a.name for a in node.names if "permissions" in a.name]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = [a.name for a in node.names]
            touches = "permissions" in module or any("permissions" in n for n in names)
            if node.level and touches:
                found.append(f"relative import of {module}")
            elif touches:
                allowed = ALLOWED.get(module, frozenset())
                found += [f"{module}.{n}" for n in names if n not in allowed]
                bound.update(a.asname or a.name for a in node.names)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr.startswith("_")
            and isinstance(node.value, ast.Name)
            and node.value.id in bound
        ):
            found.append(f"{node.value.id}.{node.attr}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name | ast.Attribute):
            called = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
            if called in ("getattr", "__import__", "import_module"):
                found.append(f"dynamic {called}")
    return found


def test_the_package_has_sources() -> None:
    names = {p.name for p in SOURCES}
    assert {*STORE_MODULES, *TRAVERSAL_MODULES} <= names


def test_store_modules_import_no_permissions() -> None:
    for name in (*STORE_MODULES, *INFERENCE_MODULES):
        text = (PACKAGE / name).read_text(encoding="utf-8")
        assert not any("permissions" in n for n in imported(text)), name


def test_every_module_is_a_store_a_traversal_or_an_inference_module() -> None:
    assert {p.name for p in SOURCES} == {*STORE_MODULES, *TRAVERSAL_MODULES, *INFERENCE_MODULES}


def test_traversal_modules_import_only_named_public_permission_symbols() -> None:
    for name in TRAVERSAL_MODULES:
        text = (PACKAGE / name).read_text(encoding="utf-8")
        assert permission_imports(text) == [], name


@pytest.mark.parametrize(
    "source",
    [
        "from brain.permissions import hit_verification\n",
        "from brain.permissions import views\n",
        "import brain.permissions.hit_verification\n",
        "import brain.permissions.evaluator as ev\n",
        "from brain.permissions.evaluator import visible\n",
        "from brain.permissions.hit_verification import _rows\n",
        "from brain.permissions.hit_verification import Verified\n",
        "from brain.permissions.views import get_asset\n",
        "from brain.permissions.permission_policy import decide\n",
        "from brain import permissions\n",
        "from ..permissions.views import VisibleAsset\n",
        "from brain.permissions.views import VisibleAsset\nx = VisibleAsset._fields\n",
        "from brain.permissions.hit_verification import Hit\nx = getattr(Hit, 'a')\n",
    ],
)
def test_the_import_rule_refuses(source: str) -> None:
    assert permission_imports(source)


def test_the_import_rule_allows_the_named_symbols() -> None:
    source = "".join(
        f"from {module} import {', '.join(sorted(names))}\n" for module, names in ALLOWED.items()
    )
    assert permission_imports(source) == []


def test_no_module_names_content_columns_or_the_evidence_table() -> None:
    for source in SOURCES:
        text = source.read_text(encoding="utf-8")
        assert "permission_evidence" not in text, source.name
        assert CONTENT_COLUMNS.search(text) is None, source.name


def test_custom_reprs_are_fixed_text() -> None:
    text = (PACKAGE / "related_types.py").read_text(encoding="utf-8")
    returns = [
        node.value
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.FunctionDef) and node.name == "__repr__"
        for node in ast.walk(node)
        if isinstance(node, ast.Return)
    ]
    assert len(returns) == 3
    assert all(
        isinstance(value, ast.Constant) and isinstance(value.value, str) for value in returns
    )


def test_every_module_is_under_the_line_cap() -> None:
    for source in SOURCES:
        assert len(source.read_text(encoding="utf-8").splitlines()) <= 300, source.name


def test_pure_modules_do_no_io() -> None:
    pure = ("vocabulary_policy.py", "conflict_calc.py", "graph_calc.py", "inference_calc.py")
    for name in pure:
        text = (PACKAGE / name).read_text(encoding="utf-8")
        assert not re.search(r"import (psycopg|os|sys|socket|pathlib)|open\(", text), name


def test_value_modules_hold_no_sql_and_no_driver() -> None:
    for name in ("graph_calc.py", "related_types.py", "inference_calc.py"):
        text = (PACKAGE / name).read_text(encoding="utf-8")
        assert "psycopg" not in text, name
        assert not re.search(r"\b(SELECT|INSERT|UPDATE|DELETE|execute)\b", text), name
