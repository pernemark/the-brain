"""Criterion 1: the package holds only pure modules, imports little and registers nothing."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

import brain.connectors.web as web_package

PACKAGE_DIR = Path(web_package.__file__ or "").parent
MODULES = sorted(p for p in PACKAGE_DIR.glob("*.py") if p.name != "__init__.py")


def test_modules_are_pure() -> None:
    assert MODULES, "the package holds modules"
    for path in MODULES:
        assert path.name.endswith(("_policy.py", "_calc.py")), path.name
    init = ast.parse((PACKAGE_DIR / "__init__.py").read_text(encoding="utf-8"))
    assert len(init.body) == 1
    node = init.body[0]
    assert isinstance(node, ast.Expr)
    assert isinstance(node.value, ast.Constant)
    assert isinstance(node.value.value, str)


def test_no_subpackages_or_other_files() -> None:
    assert not [p for p in PACKAGE_DIR.iterdir() if p.is_dir() and p.name != "__pycache__"]


def test_connectors_is_a_namespace_package() -> None:
    """Decision 1: no ``__init__.py`` directly in ``src/brain/connectors`` or the tests."""
    assert not (PACKAGE_DIR.parent / "__init__.py").exists()
    assert not (Path(__file__).parent.parent / "__init__.py").exists()


def _imported(path: Path) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "absolute imports only"
            base = node.module or ""
            names += [base] + [f"{base}.{alias.name}" for alias in node.names]
    return names


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_imports_are_stdlib_connector_api_or_own_package(path: Path) -> None:
    for name in _imported(path):
        top = name.split(".")[0]
        assert top != "urllib", f"{path.name} imports urllib"
        if top == "brain":
            assert name in {"brain.core", "brain.core.connector_api"} or name.startswith(
                "brain.connectors.web"
            ), f"{path.name} imports {name}"
        else:
            assert top in sys.stdlib_module_names or top == "__future__", f"{path.name}: {name}"


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_text_ok_is_called_through_the_module(path: Path) -> None:
    """Rule 18: never ``from ... import text_ok`` and never an inline copy of the predicate."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            assert "text_ok" not in [alias.name for alias in node.names]
        if isinstance(node, ast.FunctionDef):
            assert node.name != "text_ok"


def test_no_factory() -> None:
    """Importing every module in a fresh interpreter registers nothing and prints nothing."""
    code = (
        "import importlib, sys\n"
        "from brain.core import connector_api\n"
        "before = connector_api.registered_types()\n"
        "for name in sys.argv[1:]:\n"
        "    importlib.import_module('brain.connectors.web.' + name)\n"
        "assert connector_api.registered_types() == before\n"
        "print('ok')\n"
    )
    names = [path.stem for path in MODULES]
    done = subprocess.run(
        [sys.executable, "-I", "-c", code, *names], capture_output=True, text=True, check=False
    )
    assert (done.returncode, done.stdout.strip(), done.stderr) == (0, "ok", "")
    for path in MODULES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = getattr(node, "attr", None) or getattr(node, "id", None) or ""
            assert name != "register", path.name
            assert not (isinstance(node, ast.FunctionDef) and node.name.endswith("factory"))
