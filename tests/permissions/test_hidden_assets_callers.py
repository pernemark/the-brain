"""Only ``brain.relationships.traversal`` may use ``brain.permissions.hidden_assets`` (M10-21): its
answer only leaves assets out and verifies none. The parser is ``tests.test_architecture``'s,
imported, never copied. Tests are not scanned. No service is needed.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.test_architecture import (
    SRC_ROOT,
    Violation,
    build_tree,
    imports_of,
    modules,
    package_of,
    under,
)

MODULE = "brain.permissions.hidden_assets"
PACKAGE_STAR = "brain.permissions.*"
NAMES = frozenset({"hidden_assets", "not_hidden"})
ALLOWED = ("permissions/hidden_assets.py", "relationships/traversal.py")


def _names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, ast.alias):
        return [node.name.rpartition(".")[2], node.asname or ""]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value.rpartition(".")[2]]
    return []


def check_callers(root: Path) -> list[Violation]:
    """Outside the two modules: an import of the module or of everything in its package, and any
    name, attribute or text that is the module's or its function's."""
    found: list[Violation] = []
    for path, shown, tree in modules(root):
        if path.relative_to(root).as_posix() in ALLOWED:
            continue
        lines = [
            ref.line
            for ref in imports_of(tree, package_of(root, path))
            if ref.name is not None and (under(ref.name, MODULE) or ref.name == PACKAGE_STAR)
        ]
        lines += [
            getattr(node, "lineno", 1)
            for node in ast.walk(tree)
            if NAMES.intersection(_names(node))
        ]
        found += [Violation(shown, line, "hidden-assets", "uses it") for line in set(lines)]
    return found


def test_only_the_traversal_uses_it() -> None:
    assert check_callers(SRC_ROOT) == []
    source = (SRC_ROOT / ALLOWED[1]).read_text(encoding="utf-8")
    assert f"from {MODULE} import not_hidden" in source


FORMS = {
    "function": "from brain.permissions.hidden_assets import not_hidden\n",
    "renamed": "from brain.permissions.hidden_assets import not_hidden as ask\n",
    "module": "from brain.permissions import hidden_assets as sets\n",
    "plain": "import brain.permissions.hidden_assets\n",
    "relative": "from ..permissions import hidden_assets\n",
    "star": "from brain.permissions import *\n",
    "through the caller": "from brain.relationships.traversal import not_hidden\n",
    "attribute": "from brain.relationships import traversal\n\nask = traversal.not_hidden\n",
    "dynamic": (
        'import importlib\n\nask = importlib.import_module("brain.permissions.hidden_assets")\n'
    ),
    "getattr": (
        'from brain.relationships import traversal\n\nask = getattr(traversal, "not_hidden")\n'
    ),
}


@pytest.mark.parametrize("package", ["api", "search", "mcp", "relationships", "permissions"])
@pytest.mark.parametrize("form", FORMS)
def test_every_other_use_is_flagged(tmp_path: Path, package: str, form: str) -> None:
    files = {f"{package}/__init__.py": "", f"{package}/reader.py": FORMS[form]}
    found = check_callers(build_tree(tmp_path, files))
    assert {one.path for one in found} == {f"brain/{package}/reader.py"}


def test_the_traversal_may(tmp_path: Path) -> None:
    files = {"relationships/__init__.py": "", "relationships/traversal.py": FORMS["function"]}
    assert check_callers(build_tree(tmp_path, files)) == []
