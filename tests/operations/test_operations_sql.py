"""Database access of ``brain.operations`` (M12-1 criterion 10, decision 9).

Every string literal in ``src/brain/operations/`` (read with ``ast``, docstrings included) is
checked: none names a table the operator app must never read, and none holds a data-changing
statement keyword. The rule is checked against synthetic modules too, so it cannot pass vacuously.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "brain" / "operations"
BARRED_TABLES = (
    "assets",
    "asset_revisions",
    "coverage_items",
    "coverage_counts",
    "content_objects",
    "source_secret_bindings",
)
# M12-3 decision 7: the one module that may name these two, by its exact file name.
ALLOWED_TABLES = {"gap_reads.py": frozenset({"assets", "asset_revisions"})}
WRITES = ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "ALTER", "CREATE", "DROP", "GRANT")
_WRITE = re.compile(r"\b(" + "|".join(WRITES) + r")\b", re.IGNORECASE)


def literals(source: str) -> list[tuple[int, str]]:
    """(line, text) of every ``str`` and ``bytes`` constant of ``source``."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str | bytes):
            text = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            found.append((node.lineno, text))
    return found


def problems(source: str, path: str = "synthetic.py") -> list[str]:
    """What is wrong in ``source``, the module at ``path`` within the package."""
    allowed = ALLOWED_TABLES.get(path, frozenset())
    barred = [table for table in BARRED_TABLES if table not in allowed]
    found: list[str] = []
    for line, text in literals(source):
        lowered = text.lower()
        found.extend(f"{line}: {table}" for table in barred if table in lowered)
        found.extend(f"{line}: {match.group(1).upper()}" for match in _WRITE.finditer(text))
    return found


def test_the_package_exists_and_has_sql() -> None:
    files = sorted(PACKAGE.rglob("*.py"))
    assert len(files) >= 8
    texts = [text for path in files for _, text in literals(path.read_text(encoding="utf-8"))]
    assert any("FROM sync_runs" in text for text in texts)


@pytest.mark.parametrize("path", sorted(PACKAGE.rglob("*.py")), ids=lambda p: p.name)
def test_no_literal_reaches_a_barred_table_or_writes(path: Path) -> None:
    assert problems(path.read_text(encoding="utf-8"), str(path.relative_to(PACKAGE))) == []


@pytest.mark.parametrize("table", BARRED_TABLES)
def test_a_synthetic_module_naming_a_barred_table_fails(table: str) -> None:
    assert problems(f'Q = "SELECT count(*) FROM {table}"\n')
    assert problems(f'Q = b"SELECT 1 FROM {table.upper()}"\n')


@pytest.mark.parametrize("keyword", WRITES)
def test_a_synthetic_module_holding_a_write_fails(keyword: str) -> None:
    assert problems(f'Q = "{keyword} jobs SET state = 1"\n')
    assert problems(f'def f() -> None:\n    """{keyword.lower()} something."""\n')


def test_column_names_holding_a_keyword_pass() -> None:
    assert problems('Q = "SELECT created_at, updated_at FROM jobs"\n') == []


def test_only_the_gap_reads_name_the_two_tables() -> None:
    query = 'Q = "SELECT count(*) FROM assets a JOIN asset_revisions r ON true"\n'
    assert problems(query, "gap_reads.py") == []
    for path in ("gaps.py", "gap_calc.py", "gap_reads2.py", "sub/gap_reads.py"):
        assert problems(query, path), path


@pytest.mark.parametrize(
    "table", [t for t in BARRED_TABLES if t not in ALLOWED_TABLES["gap_reads.py"]]
)
def test_the_gap_reads_name_no_other_barred_table(table: str) -> None:
    assert problems(f'Q = "SELECT count(*) FROM {table}"\n', "gap_reads.py")


@pytest.mark.parametrize("keyword", WRITES)
def test_the_gap_reads_write_nothing(keyword: str) -> None:
    assert problems(f'Q = "{keyword} assets SET path = 1"\n', "gap_reads.py")
