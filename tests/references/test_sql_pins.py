"""Library pinning for SQL migrations (M09-6 criterion 2): the build of ``sqlglot`` and the
behaviour the parser relies on. An upgrade that changes one of them fails here first."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest
import sqlglot.tokens
from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.errors import ParseError

SRC = Path(__file__).resolve().parents[2] / "src" / "brain" / "references"
MODULES = ["sql_policy", "sql_refs", "sql_statement", "sql_tokens"]
ALLOWED = {"sqlglot", "sqlglot.dialects.postgres", "sqlglot.errors", "sqlglot.tokens"}
FORBIDDEN = {
    "parse",
    "parse_one",
    "transpile",
    "get_or_raise",
    "executor",
    "optimizer",
    "planner",
    "schema",
    "diff",
}


def test_no_compiled_build() -> None:
    assert importlib.util.find_spec("sqlglotrs") is None
    assert sqlglot.tokens.SQLGLOTC_INSTALLED is False


def _tree(module: str) -> ast.Module:
    return ast.parse((SRC / f"{module}.py").read_text())


def _sqlglot_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "sqlglot":
            names.update(alias.asname or alias.name for alias in node.names)
        if isinstance(node, ast.Import):
            names.update(a.asname or a.name for a in node.names if a.name.startswith("sqlglot"))
    return names


@pytest.mark.parametrize("module", MODULES)
def test_imports_only_the_four_modules(module: str) -> None:
    for node in ast.walk(_tree(module)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sqlglot") or alias.name in ALLOWED - {"sqlglot"}
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "sqlglot":
            assert node.module in ALLOWED
            for alias in node.names:
                assert alias.name not in FORBIDDEN
                if node.module == "sqlglot":
                    assert alias.name == "exp"


@pytest.mark.parametrize("module", MODULES)
def test_no_forbidden_attribute_of_sqlglot(module: str) -> None:
    tree = _tree(module)
    names = _sqlglot_names(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN:
            root: ast.expr = node.value
            while isinstance(root, (ast.Attribute, ast.Call)):
                root = root.value if isinstance(root, ast.Attribute) else root.func
            assert not (isinstance(root, ast.Name) and root.id in names), node.attr
        if isinstance(node, ast.Name):
            assert not (node.id in FORBIDDEN and node.id in names)


def test_pin_tokens_carry_offsets_and_dollar_body_is_one_token() -> None:
    text = "SELECT 1; SELECT $$ a;\nb $$ FROM t"
    tokens = Postgres().tokenize(text)
    assert [(t.start, t.end) for t in tokens][:3] == [(0, 5), (7, 7), (8, 8)]
    body = [t for t in tokens if "a;" in t.text]
    assert len(body) == 1
    assert text[body[0].start : body[0].end + 1] == "$$ a;\nb $$"


def test_pin_identifier_position_and_quoted_flag() -> None:
    """Quoted-ness is the identifier's own ``quoted`` arg (``Identifier.quoted``), which is
    ``False`` for an unquoted name. ``Identifier.meta`` holds ``line``, ``start`` and ``end``
    only: an unquoted identifier's meta has no ``quoted`` key, so it is never read."""
    text = 'ALTER TABLE a ADD COLUMN "Q" int'
    tree = Postgres().parser(error_message_context=0).parse(Postgres().tokenize(text), text)[0]
    assert tree is not None
    plain, quoted = [i for i in tree.find_all(exp.Identifier) if i.this in ("a", "Q")]
    assert plain.quoted is False
    assert plain.args["quoted"] is False
    assert quoted.quoted is True
    assert quoted.args["quoted"] is True
    assert "line" in plain.meta
    assert "line" in quoted.meta
    assert "quoted" not in plain.meta
    assert (plain.meta["start"], quoted.meta["start"]) == (12, 25)


def test_pin_deep_nesting_raises_parse_error() -> None:
    text = "SELECT " + "(" * 5000 + "1" + ")" * 5000
    with pytest.raises(ParseError):
        Postgres().parser(error_message_context=0).parse(Postgres().tokenize(text), text)


def test_pin_max_nodes_raises_parse_error() -> None:
    text = "SELECT " + " AND ".join(f"c{n}" for n in range(300))
    parser = Postgres().parser(error_message_context=0, max_nodes=100)
    with pytest.raises(ParseError):
        parser.parse(Postgres().tokenize(text), text)


def test_pin_unsupported_statement_is_a_command() -> None:
    text = "DO $$ begin perform 1; end $$"
    parser = Postgres().parser(error_message_context=0)
    tree = parser.parse(Postgres().tokenize(text), text)[0]
    assert isinstance(tree, exp.Command)
