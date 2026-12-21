"""M09-2 criterion 10: no access decision and no content in the package."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import brain.relationships

PACKAGE = Path(brain.relationships.__file__).parent
SOURCES = sorted(PACKAGE.glob("*.py"))
CONTENT_COLUMNS = re.compile(r"\b(title|path|canonical_url|current_evidence_id)\b")


def imported(text: str) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names += [node.module or "", *(a.name for a in node.names)]
    return names


def test_the_package_has_sources() -> None:
    names = {p.name for p in SOURCES}
    assert {
        "vocabulary_policy.py",
        "claims.py",
        "conflict_calc.py",
        "store.py",
        "store_reads.py",
        "errors.py",
    } <= names


def test_no_module_imports_permissions_or_names_content_columns() -> None:
    for source in SOURCES:
        text = source.read_text(encoding="utf-8")
        assert not any("permissions" in name for name in imported(text)), source.name
        assert "permission_evidence" not in text, source.name
        assert CONTENT_COLUMNS.search(text) is None, source.name


def test_every_module_is_under_the_line_cap() -> None:
    for source in SOURCES:
        assert len(source.read_text(encoding="utf-8").splitlines()) <= 300, source.name


def test_pure_modules_do_no_io() -> None:
    for name in ("vocabulary_policy.py", "conflict_calc.py"):
        text = (PACKAGE / name).read_text(encoding="utf-8")
        assert not re.search(r"import (psycopg|os|sys|socket|pathlib)|open\(", text), name
