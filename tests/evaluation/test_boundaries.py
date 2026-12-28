"""Package boundaries of brain.evaluation (M11-1 criterion 8)."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "brain" / "evaluation"
ALLOWED_BRAIN = {
    "brain.core.connector_fields",
    "brain.core.connector_api",
    "brain.core.exact_types",
    "brain.core.embeddings",
}
# M11-5 decision 6: the entry point alone reads settings and builds the one HTTP adapter.
# M11-6 decision 1: the retriever alone speaks HTTP, to the read API, as a client does. ``httpx``
# brings h11 in, so it imports the guard of its patterns too.
PER_MODULE = {
    "embedding_main.py": {"brain.config", "brain.core.http_embedder"},
    "http_retriever.py": {"httpx", "brain.core"},
}
FORBIDDEN_STDLIB = {"socket", "subprocess", "os", "http", "urllib", "requests", "httpx", "ssl"}


def violations(source: str, module: str = "synthetic.py") -> list[str]:
    allowed = ALLOWED_BRAIN | PER_MODULE.get(module, set())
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
                or (top in FORBIDDEN_STDLIB and name not in allowed)
                or (
                    top == "brain"
                    and not (
                        name in allowed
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
        assert violations(path.read_text(encoding="utf-8"), path.name) == [], path.name


def test_modules_are_short_and_calc_is_pure() -> None:
    for path in sorted(PACKAGE.glob("*.py")):
        assert len(path.read_text(encoding="utf-8").splitlines()) <= 300, path.name
    for name in ("scorecard_calc.py", "embedding_calc.py"):
        calc = (PACKAGE / name).read_text(encoding="utf-8")
        assert "open(" not in calc
        assert "import json" not in calc
        assert "pathlib" not in calc


def test_the_new_rules_catch_a_synthetic_module() -> None:
    assert violations("from brain.config import Settings\n", "embedding_run.py") == ["brain.config"]
    assert violations(
        "from brain.core.http_embedder import HttpEmbedder\n", "embedding_run.py"
    ) == ["brain.core.http_embedder"]
    assert violations("from brain.core.embeddings import embed\n", "embedding_run.py") == []
    main = "embedding_main.py"
    assert violations("from brain.config import Settings\n", main) == []
    assert violations("from brain.core.http_embedder import HttpEmbedder\n", main) == []
    assert violations("from brain.core import embeddings_wire\n", main) == ["brain.core"]
    assert violations("import brain.core.embeddings_wire\n", main) == ["brain.core.embeddings_wire"]
    assert violations("from brain.core.embeddings_wire import x\n", main) == [
        "brain.core.embeddings_wire"
    ]
    assert violations("from brain.testing.fake_embedder import FakeEmbedder\n", main) == [
        "brain.testing.fake_embedder"
    ]
    assert violations("from brain.core.db import connect\n", main) == ["brain.core.db"]
    assert violations("import socket\n", main) == ["socket"]
    assert violations("import os\n", main) == ["os"]


def test_only_the_entry_point_reads_settings_or_builds_the_adapter() -> None:
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name == "embedding_main.py":
            continue
        text = path.read_text(encoding="utf-8")
        assert "brain.config" not in text, path.name
        assert "http_embedder" not in text, path.name
        assert "brain.testing" not in text, path.name
