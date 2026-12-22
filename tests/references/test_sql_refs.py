"""References of SQL migrations (M09-6 criterion 5). Every migration here is synthetic, written
for this test: schemas ``app`` and ``public``, tables ``orders``, ``customers``, ``order_lines``."""

from __future__ import annotations

import pytest

from brain.references import MAX_REFERENCES
from tests.references.sql_support import Row, parse, rows

MIGRATION = """\
CREATE TABLE app.customers (
  id bigint PRIMARY KEY,
  name text NOT NULL
);

CREATE TABLE app.orders (
  id bigint PRIMARY KEY,
  customer_id bigint NOT NULL REFERENCES app.customers (id),
  total numeric(10, 2)[],
  CONSTRAINT orders_fk FOREIGN KEY (customer_id) REFERENCES app.customers (id)
);

ALTER TABLE app.orders ADD COLUMN placed_at timestamptz;
CREATE INDEX orders_by_customer ON app.orders (customer_id, lower(name));
"""


def test_a_whole_migration_exactly() -> None:
    assert rows(MIGRATION) == [
        ("sql_table", "sql:app.customers", 1, 4, None),
        ("sql_column", "sql:app.customers.id", 2, 2, "BIGINT"),
        ("sql_column", "sql:app.customers.name", 3, 3, "TEXT"),
        ("sql_table", "sql:app.orders", 6, 11, None),
        ("sql_column", "sql:app.orders.id", 7, 7, "BIGINT"),
        ("sql_column", "sql:app.orders.customer_id", 8, 8, "BIGINT"),
        ("sql_column", "sql:app.orders.total", 9, 9, "DECIMAL(10, 2)[]"),
        ("sql_foreign_key", "sql:app.customers", 6, 11, None),
        ("sql_column_use", "sql:app.customers.id", 6, 11, None),
        ("sql_column_use", "sql:app.orders.customer_id", 10, 10, None),
        ("sql_column", "sql:app.orders.placed_at", 13, 13, "TIMESTAMPTZ"),
        ("sql_table_use", "sql:app.orders", 13, 13, None),
        ("sql_table_use", "sql:app.orders", 14, 14, None),
        ("sql_column_use", "sql:app.orders.customer_id", 14, 14, None),
    ]


STATEMENTS: list[tuple[str, list[Row]]] = [
    (
        "CREATE TABLE IF NOT EXISTS orders (id int)",
        [
            ("sql_table", "sql:public.orders", 1, 1, None),
            ("sql_column", "sql:public.orders.id", 1, 1, "INT"),
        ],
    ),
    (
        "CREATE VIEW app.v AS SELECT * FROM orders JOIN app.customers ON true",
        [
            ("sql_table", "sql:app.v", 1, 1, None),
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_table_use", "sql:app.customers", 1, 1, None),
        ],
    ),
    (
        "CREATE MATERIALIZED VIEW mv AS SELECT 1 FROM orders",
        [
            ("sql_table", "sql:public.mv", 1, 1, None),
            ("sql_table_use", "sql:public.orders", 1, 1, None),
        ],
    ),
    (
        "ALTER TABLE orders RENAME TO orders_old",
        [
            ("sql_table", "sql:public.orders_old", 1, 1, None),
            ("sql_table_use", "sql:public.orders", 1, 1, None),
        ],
    ),
    (
        "ALTER TABLE ONLY orders ALTER COLUMN a TYPE text, DROP COLUMN b, RENAME COLUMN c TO d",
        [
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_column_use", "sql:public.orders.a", 1, 1, None),
            ("sql_column_use", "sql:public.orders.b", 1, 1, None),
            ("sql_column_use", "sql:public.orders.c", 1, 1, None),
        ],
    ),
    (
        "ALTER TABLE orders ADD CONSTRAINT fk FOREIGN KEY (a, b) REFERENCES app.customers (x, y)",
        [
            ("sql_foreign_key", "sql:app.customers", 1, 1, None),
            ("sql_column_use", "sql:app.customers.x", 1, 1, None),
            ("sql_column_use", "sql:app.customers.y", 1, 1, None),
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_column_use", "sql:public.orders.a", 1, 1, None),
            ("sql_column_use", "sql:public.orders.b", 1, 1, None),
        ],
    ),
    (
        "ALTER TABLE orders ADD COLUMN c int REFERENCES customers",
        [
            ("sql_column", "sql:public.orders.c", 1, 1, "INT"),
            ("sql_foreign_key", "sql:public.customers", 1, 1, None),
            ("sql_table_use", "sql:public.orders", 1, 1, None),
        ],
    ),
    (
        "CREATE UNIQUE INDEX CONCURRENTLY i ON orders (a, lower(b), (c + 1))",
        [
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_column_use", "sql:public.orders.a", 1, 1, None),
        ],
    ),
    (
        "CREATE TRIGGER t AFTER INSERT ON orders FOR EACH ROW EXECUTE FUNCTION f()",
        [("sql_table_use", "sql:public.orders", 1, 1, None)],
    ),
    (
        "COMMENT ON TABLE app.orders IS 'x'",
        [("sql_table_use", "sql:app.orders", 1, 1, None)],
    ),
    (
        "COMMENT ON COLUMN app.orders.total IS 'x'",
        [
            ("sql_table_use", "sql:app.orders", 1, 1, None),
            ("sql_column_use", "sql:app.orders.total", 1, 1, None),
        ],
    ),
    (
        "GRANT SELECT ON orders TO reader",
        [("sql_table_use", "sql:public.orders", 1, 1, None)],
    ),
    (
        "CREATE TABLE child PARTITION OF orders FOR VALUES IN (1)",
        [
            ("sql_table", "sql:public.child", 1, 1, None),
            ("sql_table_use", "sql:public.orders", 1, 1, None),
        ],
    ),
    (
        "CREATE TABLE c (LIKE orders) INHERITS (customers)",
        [
            ("sql_table", "sql:public.c", 1, 1, None),
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_table_use", "sql:public.customers", 1, 1, None),
        ],
    ),
    (
        "DROP TABLE orders, app.customers",
        [
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_table_use", "sql:app.customers", 1, 1, None),
        ],
    ),
    (
        "TRUNCATE orders, customers",
        [
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_table_use", "sql:public.customers", 1, 1, None),
        ],
    ),
    (
        "INSERT INTO orders (a) SELECT a FROM customers",
        [
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_table_use", "sql:public.customers", 1, 1, None),
        ],
    ),
    (
        "UPDATE orders SET a = 1 FROM customers WHERE true",
        [
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_table_use", "sql:public.customers", 1, 1, None),
        ],
    ),
    (
        "DELETE FROM orders USING customers WHERE true",
        [
            ("sql_table_use", "sql:public.orders", 1, 1, None),
            ("sql_table_use", "sql:public.customers", 1, 1, None),
        ],
    ),
    (
        "CREATE TABLE copy AS SELECT * FROM orders",
        [
            ("sql_table", "sql:public.copy", 1, 1, None),
            ("sql_table_use", "sql:public.orders", 1, 1, None),
        ],
    ),
]


@pytest.mark.parametrize(("sql", "expected"), STATEMENTS, ids=[s[0][:40] for s in STATEMENTS])
def test_each_statement_form(sql: str, expected: list[Row]) -> None:
    assert rows(sql) == expected


def test_unquoted_names_fold_and_quoted_ones_keep_their_text() -> None:
    result = rows('CREATE TABLE APP.Orders ("Qty" int, ID int, "Order Lines" int)')
    assert result[:3] == [
        ("sql_table", "sql:app.orders", 1, 1, None),
        ("sql_column", "sql:app.orders.Qty", 1, 1, "INT"),
        ("sql_column", "sql:app.orders.id", 1, 1, "INT"),
    ]
    assert len(result) == 3  # "Order Lines" has a space: dropped
    assert dict(parse('CREATE TABLE a ("Order Lines" int)').dropped) == {"invalid": 1}
    assert rows('CREATE TABLE "Orders" (a int)')[0][1] == "sql:public.Orders"


def test_names_that_fail_the_charset_are_dropped_not_truncated() -> None:
    long = "a" * 63
    assert rows(f"DROP TABLE {long}")[0][1] == f"sql:public.{long}"
    for name in ("a" * 64, "ärende", '"a.b"', '"a b"', '"1a"', '"a\\x01"'):
        parsed = parse(f"DROP TABLE {name}")
        assert parsed.references == (), name
        assert dict(parsed.dropped) == {"invalid": 1}, name
    parsed = parse("DROP TABLE db.s.t")
    assert parsed.references == ()
    assert dict(parsed.dropped) == {"invalid": 1}
    assert rows("DROP TABLE _t$1")[0][1] == "sql:public._t$1"


def test_with_names_are_not_tables() -> None:
    sql = "WITH x AS (SELECT 1 FROM orders) INSERT INTO customers SELECT * FROM x, app.x"
    assert [r[:2] for r in rows(sql)] == [
        ("sql_table_use", "sql:public.orders"),
        ("sql_table_use", "sql:public.customers"),
        ("sql_table_use", "sql:app.x"),
    ]
    assert rows("CREATE VIEW v AS WITH t AS (SELECT 1) SELECT * FROM t")[1:] == []


def test_schema_type_and_table_functions_give_nothing() -> None:
    assert parse("CREATE SCHEMA app; CREATE TYPE mood AS ENUM ('a');").references == ()
    assert [r[:2] for r in rows("SELECT * FROM generate_series(1, 3) AS g")] == []
    assert parse("DROP SCHEMA app").references == ()
    assert parse("GRANT USAGE ON SCHEMA app TO reader").references == ()


def test_search_path_makes_unqualified_names_unresolved() -> None:
    sql = (
        "DROP TABLE before;\n"
        "SET search_path TO app;\n"
        "DROP TABLE unqualified;\n"
        "DROP TABLE app.qualified;\n"
    )
    parsed = parse(sql)
    assert [r.target for r in parsed.references] == ["sql:public.before", "sql:app.qualified"]
    assert dict(parsed.dropped) == {"unresolved": 1}
    for form in ("SET SESSION search_path = x", "SET LOCAL search_path TO x, y", "SET SCHEMA 'x'"):
        assert dict(parse(f"{form}; DROP TABLE t").dropped) == {"unresolved": 1}, form
    assert parse("SET statement_timeout = 0; DROP TABLE t").dropped == ()


def test_function_and_do_bodies_give_nothing() -> None:
    sql = (
        "CREATE FUNCTION f() RETURNS int AS $$ SELECT 1 FROM secret_table $$ LANGUAGE sql;\n"
        "DO $$ BEGIN INSERT INTO other_table VALUES (1); END $$;\n"
        "CREATE TABLE kept (a int);\n"
    )
    parsed = parse(sql)
    assert [r.target for r in parsed.references] == ["sql:public.kept", "sql:public.kept.a"]
    assert dict(parsed.dropped) == {"unsupported": 1}


def test_a_column_type_that_cannot_be_a_qualifier_is_counted() -> None:
    parsed = parse("CREATE TABLE b (k varchar(" + "1" * 300 + "), n int)")
    assert [(r.target, r.qualifier) for r in parsed.references] == [
        ("sql:public.b", None),
        ("sql:public.b.k", None),
        ("sql:public.b.n", "INT"),
    ]
    assert dict(parsed.dropped) == {"type": 1}
    # 255 characters is the longest type kept
    kept = parse("CREATE TABLE b (k varchar(" + "1" * 246 + "))")
    assert len(kept.references[1].qualifier or "") == 255
    assert kept.dropped == ()


def test_distinct_references_once_and_in_document_order() -> None:
    sql = "DROP TABLE a; DROP TABLE a;\nDROP TABLE b;\nDROP TABLE a, a"
    assert [(r[1], r[2]) for r in rows(sql)] == [
        ("sql:public.a", 1),
        ("sql:public.b", 2),
        ("sql:public.a", 3),
    ]


def test_references_are_cut_at_the_bound() -> None:
    per_statement = 3_000
    statements = [
        "DROP TABLE " + ", ".join(f"t{n}" for n in range(k, k + per_statement)) + ";"
        for k in range(0, 4 * per_statement, per_statement)
    ]
    parsed = parse("\n".join(statements))
    assert len(parsed.references) == MAX_REFERENCES
    assert parsed.truncated is True
    assert parsed.references[-1].target == f"sql:public.t{MAX_REFERENCES - 1}"
    assert parse("DROP TABLE a").truncated is False
