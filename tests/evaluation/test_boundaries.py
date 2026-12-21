"""Package boundaries of brain.evaluation (M11-1 criterion 8)."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "brain" / "evaluation"
ALLOWED_BRAIN = {
    "brain.core.connector_fields",
    "brain.core.connector_api",
    "brain.core.exact_types",
}
FORBIDDEN_STDLIB = {"socket", "subprocess", "os", "http", "urllib", "requests", "httpx", "ssl"}


def violations(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
            if node.level:
                names = ["relative"]
        for name in names:
            top = name.split(".")[0]
            if (
                name == "relative"
                or top in FORBIDDEN_STDLIB
                or (
                    top == "brain"
                    and not (
                        name in ALLOWED_BRAIN
                        or name == "brain.evaluation"
                        or name.startswith("brain.evaluation.")
                    )
                )
            ):
                found.append(name)
    return found


def test_the_checker_catches_a_synthetic_module() -> None:
    assert violations("from brain.core.db import connect\n") == ["brain.core.db"]
    assert violations("import socket\n") == ["socket"]
    assert violations("import os\n") == ["os"]
    assert violations("from brain.core.exact_types import is_exactly\n") == []


def test_package_imports_only_what_the_item_allows() -> None:
    for path in sorted(PACKAGE.glob("*.py")):
        assert violations(path.read_text(encoding="utf-8")) == [], path.name


def test_modules_are_short_and_calc_is_pure() -> None:
    for path in sorted(PACKAGE.glob("*.py")):
        assert len(path.read_text(encoding="utf-8").splitlines()) <= 300, path.name
    calc = (PACKAGE / "scorecard_calc.py").read_text(encoding="utf-8")
    assert "open(" not in calc
    assert "import json" not in calc
    assert "pathlib" not in calc
