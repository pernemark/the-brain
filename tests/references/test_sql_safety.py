"""Bounds, refusals and input safety of ``parse_sql`` (M09-6 criterion 3). Synthetic SQL."""

from __future__ import annotations

import logging
import random
import sys

import pytest

from brain.references import (
    MAX_SQL_BYTES,
    MAX_SQL_STATEMENTS,
    MAX_SQL_TOKENS,
    MAX_STATEMENT_NODES,
    Parsed,
    ParseRefused,
    parse_sql,
)
from tests.references.sql_support import parse, refused

TABLE = "CREATE TABLE kept (a int);"
KEPT = ["sql:public.kept", "sql:public.kept.a"]


def targets(parsed: Parsed) -> list[str]:
    return [r.target for r in parsed.references]


def test_the_constants() -> None:
    assert (MAX_SQL_BYTES, MAX_SQL_TOKENS, MAX_SQL_STATEMENTS) == (262_144, 60_000, 2_000)
    assert MAX_STATEMENT_NODES == 10_000


@pytest.mark.parametrize(
    "data", ["CREATE TABLE a (b int)", bytearray(b"x"), None, 5, memoryview(b"x")]
)
def test_not_bytes_is_too_large(data: object) -> None:
    assert refused(data) == "too_large"


def test_byte_bound() -> None:
    assert refused(b" " * (MAX_SQL_BYTES + 1)) == "too_large"
    assert parse_sql(b" " * MAX_SQL_BYTES).references == ()
    # checked before decoding: invalid UTF-8 over the bound is still too_large
    assert refused(b"\xff" * (MAX_SQL_BYTES + 1)) == "too_large"


def test_bytes_subclass_is_refused() -> None:
    class Sub(bytes):
        pass

    assert refused(Sub(b"x")) == "too_large"


def test_text_rules() -> None:
    assert refused(b"CREATE TABLE a (\xff int)") == "not_text"
    assert refused(b"CREATE TABLE a (b int);\x00") == "not_text"
    assert refused("CREATE TABLE a (b\u0000 int)".encode()) == "not_text"
    bom = "\ufeff".encode() + TABLE.encode()
    assert targets(parse_sql(bom)) == KEPT
    twice = parse_sql("\ufeff\ufeff".encode() + TABLE.encode())  # only one BOM goes
    assert dict(twice.dropped) == {"statement": 1}


@pytest.mark.parametrize(
    "sql",
    ["SELECT 'abc", "SELECT $$abc", "SELECT $tag$ abc $$", "SELECT /* abc", 'SELECT "abc'],
)
def test_unterminated_is_not_sql(sql: str) -> None:
    assert refused(sql.encode()) == "not_sql"


def test_token_bound() -> None:
    assert refused(b"a " * (MAX_SQL_TOKENS + 1)) == "too_many_tokens"
    assert parse_sql(b"a " * MAX_SQL_TOKENS).references == ()
    assert parse_sql(b";" * (MAX_SQL_TOKENS)).references == ()
    assert refused(b";" * (MAX_SQL_TOKENS + 1)) == "too_many_tokens"


def test_statement_bound() -> None:
    one = b"SELECT 1;"
    assert refused(one * (MAX_SQL_STATEMENTS + 1)) == "too_many_statements"
    assert parse_sql(one * MAX_SQL_STATEMENTS).references == ()
    # empty runs between semicolons are not statements
    assert parse_sql(b";" * 5000).references == ()


def test_nesting_drops_the_statement_and_goes_on() -> None:
    deep = {
        "parens": "SELECT " + "(" * 10_000 + "1" + ")" * 10_000,
        "arrays": "SELECT " + "ARRAY[" * 10_000 + "1" + "]" * 10_000,
        "subqueries": "SELECT " + "(SELECT " * 10_000 + "1" + ")" * 10_000,
    }
    for name, sql in deep.items():
        parsed = parse(f"{sql};\n{TABLE}")
        assert targets(parsed) == KEPT, name
        assert dict(parsed.dropped) == {"statement": 1}, name


def test_nesting_with_a_low_recursion_limit() -> None:
    depth = 0
    frame = sys._getframe()
    while frame is not None:
        depth += 1
        frame = frame.f_back  # type: ignore[assignment]
    sql = f"SELECT {'(' * 10_000}1{')' * 10_000};\n{TABLE}".encode()
    old = sys.getrecursionlimit()
    sys.setrecursionlimit(depth + 150)  # 150 frames of room: the pytest stack is already deep
    try:
        parsed = parse_sql(sql)
    finally:
        sys.setrecursionlimit(old)
    assert targets(parsed) == KEPT
    assert dict(parsed.dropped) == {"statement": 1}


def test_statement_over_the_node_bound() -> None:
    chain = "SELECT " + " AND ".join(f"c{n}" for n in range(12_000))
    parsed = parse(f"{chain};\n{TABLE}")
    assert targets(parsed) == KEPT
    assert dict(parsed.dropped) == {"statement": 1}


def test_wide_table_with_foreign_keys_is_parsed() -> None:
    columns = ",\n".join(f"c{n} int REFERENCES t{n} (id)" for n in range(300))
    parsed = parse(f"CREATE TABLE wide (\n{columns}\n);")
    kinds = [r.kind for r in parsed.references]
    assert kinds.count("sql_column") == 300
    assert kinds.count("sql_foreign_key") == 300
    assert parsed.dropped == ()


MARKER = "ZEBRAMARKER"


def _everywhere(caught: BaseException | None, records: list[logging.LogRecord]) -> str:
    texts = [r.getMessage() + repr(r.args) + str(r.exc_info) for r in records]
    chain = []
    while caught is not None:
        chain += [str(caught), repr(caught), repr(caught.args)]
        caught = caught.__cause__ or caught.__context__
    return "\n".join(texts + chain)


@pytest.mark.parametrize(
    "sql",
    [
        f"CREATE TABLE {MARKER}_a (x int,,;\n{TABLE}",
        f"DO $$ BEGIN PERFORM {MARKER}_b; END $$;\n{TABLE}",
        f"CREATE TABLE {MARKER}_c (x int REFERENCES );\n{TABLE}",
        f"SELECT {MARKER}_d FROM;\n{TABLE}",
        f"GRANT SELECT ON ALL TABLES IN SCHEMA {MARKER}_e TO x;\n{TABLE}",
    ],
)
def test_no_input_in_results_or_logs(sql: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="sqlglot")
    parsed = parse(sql)
    assert targets(parsed) == KEPT
    assert parsed.dropped != ()
    assert MARKER not in repr(parsed)
    assert MARKER not in _everywhere(None, caplog.records)


@pytest.mark.parametrize(
    "sql", [f"SELECT '{MARKER}_f", f"SELECT $${MARKER}_g", f"/* {MARKER}_h", f'SELECT "{MARKER}_i']
)
def test_no_input_in_a_refusal(sql: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="sqlglot")
    with pytest.raises(ParseRefused) as caught:
        parse_sql(sql.encode())
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert MARKER not in _everywhere(caught.value, caplog.records)


def test_no_input_in_a_refusal_for_bytes_and_bounds() -> None:
    for data in (f"{MARKER}\xff".encode("latin-1"), f"{MARKER};\x00".encode()):
        with pytest.raises(ParseRefused) as caught:
            parse_sql(data)
        assert MARKER not in _everywhere(caught.value, [])


VOCABULARY = [
    "CREATE", "TABLE", "ALTER", "ADD", "COLUMN", "DROP", "INDEX", "VIEW", "AS", "SELECT", "FROM",
    "WHERE", "REFERENCES", "FOREIGN", "KEY", "PRIMARY", "ON", "INSERT", "INTO", "WITH", "SET",
    "search_path", "$$", "$tag$", "'", '"', "(", ")", "[", "]", ",", ";", ".", "=", "+", "-", "*",
    "::", "--", "/*", "*/", "\n", "a", "b1", "orders", '"Q x"', "int", "numeric(10,2)", "1", "\\",
]  # fmt: skip


def test_seeded_fuzz_gets_only_a_result_or_a_refusal() -> None:
    rng = random.Random(20261221)
    outcomes = {"parsed": 0, "refused": 0}
    for _ in range(2_000):
        words = [rng.choice(VOCABULARY) for _ in range(rng.randint(0, 60))]
        data = " ".join(words).encode()
        try:
            result = parse_sql(data)
        except ParseRefused:
            outcomes["refused"] += 1
        else:
            assert isinstance(result, Parsed)
            outcomes["parsed"] += 1
    assert outcomes["parsed"] > 100
    assert outcomes["refused"] > 100
