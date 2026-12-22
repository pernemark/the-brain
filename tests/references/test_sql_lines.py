"""Statements and line anchors of SQL migrations (M09-6 criterion 4). Synthetic SQL."""

from __future__ import annotations

from tests.references.sql_support import parse, rows


def test_statement_spans_lines_with_comments_and_dollar_default() -> None:
    sql = (
        "-- before the statement\n"  # 1
        "\n"  # 2
        "/* block\n"  # 3 (comment, not part of the statement)
        "comment */\n"  # 4
        "CREATE TABLE app.orders (\n"  # 5
        "  id bigint,\n"  # 6
        "  note text DEFAULT $$one\n"  # 7
        "two\n"  # 8
        "three$$, -- inside\n"  # 9
        "  qty int\n"  # 10
        ");\n"  # 11
    )
    assert rows(sql) == [
        ("sql_table", "sql:app.orders", 5, 11, None),
        ("sql_column", "sql:app.orders.id", 6, 6, "BIGINT"),
        ("sql_column", "sql:app.orders.note", 7, 7, "TEXT"),
        ("sql_column", "sql:app.orders.qty", 10, 10, "INT"),
    ]


def test_two_statements_on_one_line() -> None:
    assert rows("CREATE TABLE a (x int); DROP TABLE b;") == [
        ("sql_table", "sql:public.a", 1, 1, None),
        ("sql_column", "sql:public.a.x", 1, 1, "INT"),
        ("sql_table_use", "sql:public.b", 1, 1, None),
    ]


def test_crlf_counts_lines_and_a_lone_cr_does_not() -> None:
    crlf = "CREATE TABLE a (\r\n  x int,\r\n  y int\r\n);\r\nDROP TABLE b;\r\n"
    assert [(r[1], r[2], r[3]) for r in rows(crlf)] == [
        ("sql:public.a", 1, 4),
        ("sql:public.a.x", 2, 2),
        ("sql:public.a.y", 3, 3),
        ("sql:public.b", 5, 5),
    ]
    lone = "CREATE TABLE a (x int);\rDROP TABLE b;\r"
    assert [(r[1], r[2], r[3]) for r in rows(lone)][-1] == ("sql:public.b", 1, 1)


def test_statement_without_final_semicolon() -> None:
    assert rows("CREATE TABLE a (\n x int\n)") == [
        ("sql_table", "sql:public.a", 1, 3, None),
        ("sql_column", "sql:public.a.x", 2, 2, "INT"),
    ]


def test_column_definition_over_two_lines_anchors_its_name_line() -> None:
    sql = "CREATE TABLE a (\n  total\n    numeric(10,\n 2)\n);"
    assert rows(sql)[1] == ("sql_column", "sql:public.a.total", 2, 2, "DECIMAL(10, 2)")


def test_empty_statements_are_not_statements() -> None:
    assert parse(";;;\n;").references == ()
    assert parse("").references == ()
    assert parse("-- only a comment\n").references == ()
