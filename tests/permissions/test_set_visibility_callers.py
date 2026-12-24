"""Only ``brain.search.code_search`` may use ``brain.permissions.set_visibility`` (M08-16 criterion
5): its answer chooses which repositories are searched and verifies no hit. The parser is
``tests.test_architecture``'s, imported, never copied. Tests are not scanned. No service is needed.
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

MODULE = "brain.permissions.set_visibility"
PACKAGE_STAR = "brain.permissions.*"
NAMES = frozenset({"set_visibility", "whole_sets"})
ALLOWED = ("permissions/set_visibility.py", "search/code_search.py")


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
        found += [Violation(shown, line, "set-visibility", "uses it") for line in set(lines)]
    return found


def test_only_code_search_uses_it() -> None:
    assert check_callers(SRC_ROOT) == []
    source = (SRC_ROOT / ALLOWED[1]).read_text(encoding="utf-8")
    assert f"from {MODULE} import whole_sets" in source


FORMS = {
    "function": "from brain.permissions.set_visibility import whole_sets\n",
    "renamed": "from brain.permissions.set_visibility import whole_sets as ask\n",
    "module": "from brain.permissions import set_visibility as sets\n",
    "plain": "import brain.permissions.set_visibility\n",
    "relative": "from ..permissions import set_visibility\n",
    "star": "from brain.permissions import *\n",
    "through the caller": "from brain.search.code_search import whole_sets\n",
    "attribute": "from brain.search import code_search\n\nask = code_search.whole_sets\n",
    "dynamic": (
        'import importlib\n\nask = importlib.import_module("brain.permissions.set_visibility")\n'
    ),
    "getattr": 'from brain.search import code_search\n\nask = getattr(code_search, "whole_sets")\n',
}


@pytest.mark.parametrize("package", ["api", "search", "mcp", "relationships", "permissions"])
@pytest.mark.parametrize("form", FORMS)
def test_every_other_use_is_flagged(tmp_path: Path, package: str, form: str) -> None:
    files = {f"{package}/__init__.py": "", f"{package}/reader.py": FORMS[form]}
    found = check_callers(build_tree(tmp_path, files))
    assert {one.path for one in found} == {f"brain/{package}/reader.py"}


def test_code_search_may(tmp_path: Path) -> None:
    files = {"search/__init__.py": "", "search/code_search.py": FORMS["function"]}
    assert check_callers(build_tree(tmp_path, files)) == []
