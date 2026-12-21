"""Package boundaries of ``brain.connectors.confluence`` (M06-1 criterion 1).

Synthetic: no fixture data; the tests parse the package's own source.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import brain.connectors.confluence as package

ROOT = Path(package.__file__).parent
OWN = "brain.connectors.confluence"
CONTRACT = "brain.core.connector_api"


def _trees() -> dict[str, ast.Module]:
    return {path.name: ast.parse(path.read_text("utf-8")) for path in sorted(ROOT.glob("*.py"))}


def _imports(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative imports are not used"
            found.add(node.module or "")
    return found


def test_imports_only_the_contract() -> None:
    assert len(_trees()) == 7
    for name, tree in _trees().items():
        for module in _imports(tree):
            top = module.split(".")[0]
            allowed = (
                module in (CONTRACT, OWN)
                or module.startswith(OWN + ".")
                or (top in sys.stdlib_module_names and top != "brain")
            )
            assert allowed, (name, module)
        if name.endswith("_policy.py"):
            banned = {"urllib", "logging", "os", "io", "asyncio", "socket", "http", "pathlib"}
            assert not {m.split(".")[0] for m in _imports(tree)} & banned, name
            calls = {
                node.func.id
                for node in ast.walk(tree)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            }
            assert "open" not in calls, name


def test_no_factory_no_registration() -> None:
    assert package.CONNECTOR_TYPE == "confluence"
    assert package.NAMESPACE == "confluence"
    for name, tree in _trees().items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name | ast.Attribute):
                ident = node.id if isinstance(node, ast.Name) else node.attr
                assert ident not in ("register", "ConnectorFactory", "Connector"), name
            if isinstance(node, ast.alias):
                assert node.name not in ("register", "ConnectorFactory", "Connector"), name
            if isinstance(node, ast.FunctionDef | ast.ClassDef):
                assert "factory" not in node.name.lower(), name


def test_no_logging() -> None:
    for name, tree in _trees().items():
        assert not any(m.split(".")[0] == "logging" for m in _imports(tree)), name
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id != "print", name
