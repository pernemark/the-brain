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
# M12-36: the table of the database roles (two files, M13-20) names every table and privilege, the
# rules of the check name a privilege, and all three reach no database; the command that gives the
# rights holds these statements and no other write.
RIGHTS_TABLES = ("database_grants_tables_policy.py", "database_grants_policy.py")
RIGHTS_RULES = "database_access_policy.py"
RIGHTS_COMMAND = "database_roles.py"
# M13-15 decision 7: the table of the operator's tools names commands (`onboard update`), and the
# texts of the tools say what they do. Exempt from the words, by exact name, and not from the
# tables; both reach no database.
TEXTS = (
    *("operator_tools_policy.py", "mcp_text_parts.py", "mcp_texts.py", "mcp_write_texts.py"),
    *("mcp_request_texts.py", "mcp_change_texts.py", "operator_tool_kinds_policy.py"),
    *("mcp_identity_texts.py", "mcp_job_texts.py", "mcp_instructions_texts.py"),
)
_BOUNDS = "request_body_policy.py"  # names and bounds for the texts; it imports nothing of brain
# What such a module may import of the package: one of its own kind, which is checked as itself.
_PLAIN = tuple(
    f"brain.operations.{name.removesuffix('.py')}." for name in (*RIGHTS_TABLES, *TEXTS, _BOUNDS)
)
WRITES = ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "ALTER", "CREATE", "DROP", "GRANT")
_WRITE = re.compile(r"\b(" + "|".join(WRITES) + r")\b", re.IGNORECASE)
# The whole of each literal of the command that holds such a word: rights, never rows or objects.
_RIGHTS = re.compile(
    r"GRANT (USAGE ON (?:SCHEMA|SEQUENCE)|\{\}\{\} ON TABLE|EXECUTE ON FUNCTION) [{}.()TO ]*"
    r"|ALTER DEFAULT PRIVILEGES \{\} REVOKE ALL ON \{\} FROM \{\} CASCADE| with grant option"
)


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
        if path in (RIGHTS_RULES, *TEXTS) or (path == RIGHTS_COMMAND and _RIGHTS.fullmatch(text)):
            continue
        found.extend(f"{line}: {match.group(1).upper()}" for match in _WRITE.finditer(text))
    return found


def database_imports(source: str) -> list[str]:
    """What ``source`` imports that can reach a database."""
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.extend(f"{node.module}.{alias.name}" for alias in node.names)
    allowed = ("collections.", "dataclasses.", "enum.", "types.", "typing.", "__future__.")
    types = {f"mcp.types.{name}" for name in ("Tool", "ToolAnnotations")}  # plain models
    left = [name for name in names if not name.startswith((*allowed, *_PLAIN))]
    return [name for name in left if name not in types]


def test_the_package_exists_and_has_sql() -> None:
    files = sorted(PACKAGE.rglob("*.py"))
    assert len(files) >= 8
    texts = [text for path in files for _, text in literals(path.read_text(encoding="utf-8"))]
    assert any("FROM sync_runs" in text for text in texts)


@pytest.mark.parametrize("path", sorted(PACKAGE.rglob("*.py")), ids=lambda p: p.name)
def test_no_literal_reaches_a_barred_table_or_writes(path: Path) -> None:
    source, name = path.read_text(encoding="utf-8"), str(path.relative_to(PACKAGE))
    if name in (*RIGHTS_TABLES, RIGHTS_RULES, *TEXTS):
        assert database_imports(source) == []
    if name == _BOUNDS:
        assert "from brain" not in source
        assert "import brain" not in source
    if name not in RIGHTS_TABLES:
        assert problems(source, name) == []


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


# M08-31: which repository an item belongs to, and that it is a file.
_COMPARED = ("split_part(a.external_id, '/', 2)", "a.external_id ~ '")
_NAMES = re.compile(r"\b(external_id|path|title|canonical_url|source_revision)\b")


def names_given(source: str) -> list[str]:
    """The names of an item that a statement of the gap reads does more with than to compare."""
    found: list[str] = []
    for _, text in literals(source):
        if "SELECT " in text:
            for compared in _COMPARED:
                text = text.replace(compared, "")
            found += _NAMES.findall(text)
    return found


def test_the_gap_reads_give_no_name_of_an_item() -> None:
    source = (PACKAGE / "gap_reads.py").read_text(encoding="utf-8")
    assert all(compared in source for compared in _COMPARED)
    assert names_given(source) == []
    assert names_given('Q = "SELECT a.external_id, count(*) FROM assets a"\n') == ["external_id"]
    assert names_given('Q = "SELECT f.path FROM code_index_files f"\n') == ["path"]
    assert names_given("Q = \"SELECT 1 FROM assets a WHERE a.external_id ~ 'x'\"\n") == []


@pytest.mark.parametrize("keyword", WRITES)
def test_the_gap_reads_write_nothing(keyword: str) -> None:
    assert problems(f'Q = "{keyword} assets SET path = 1"\n', "gap_reads.py")


@pytest.mark.parametrize("table", BARRED_TABLES)
def test_the_rules_of_the_check_name_no_barred_table(table: str) -> None:
    assert problems(f'Q = "SELECT count(*) FROM {table}"\n', RIGHTS_RULES)
    assert problems('Q = "CREATE"\n', RIGHTS_RULES) == []


@pytest.mark.parametrize("path", TEXTS)
def test_the_texts_of_the_tools_may_name_a_change_and_no_barred_table(path: str) -> None:
    assert problems('Q = "brain.worker.onboard update"\n', path) == []
    for other in ("mcp_server.py", "sub/" + path, "x" + path):
        assert problems('Q = "brain.worker.onboard update"\n', other), other
    for table in BARRED_TABLES:
        assert problems(f'Q = "the {table}"\n', path)


def test_the_policy_of_the_rights_reaches_no_database() -> None:
    for line in (
        *("import psycopg", "from psycopg import sql", "from brain.core import db"),
        *("from brain.core.db import Database", "from brain.operations import database_roles"),
        *("from . import database_roles", "import importlib", "import mcp.types"),
        *("from mcp.server import Server", "from mcp.types import TextContent"),
    ):
        assert database_imports(f"{line}\n"), line


@pytest.mark.parametrize("keyword", WRITES)
def test_the_command_for_the_rights_changes_no_row(keyword: str) -> None:
    assert problems(f'Q = "{keyword} jobs SET state = 1"\n', RIGHTS_COMMAND)
    for on in ("SCHEMA {}", "SEQUENCE {}.{}"):
        granting = f'Q = "GRANT USAGE ON {on} TO {{}}"\n'
        assert problems(granting, RIGHTS_COMMAND) == []
        assert problems(granting)
    for table in BARRED_TABLES:
        for kind in ("SCHEMA", "SEQUENCE"):
            assert problems(f'Q = "GRANT USAGE ON {kind} {table}"\n', RIGHTS_COMMAND)


@pytest.mark.parametrize(
    "right",
    [
        "UPDATE ON SEQUENCE {}.{} TO {}",  # it allows setval (M12-75)
        "ALL ON SEQUENCE {}.{} TO {}",
        "USAGE ON SEQUENCE {}.{} TO {} WITH GRANT OPTION",
    ],
)
def test_the_command_gives_only_the_next_number_of_a_sequence(right: str) -> None:
    assert problems(f'Q = "GRANT {right}"\n', RIGHTS_COMMAND)
