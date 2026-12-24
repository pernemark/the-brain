"""The page of the ledger that the bucket check reads (M12-38 criterion 1): an index scan in byte
order, without a sort. Real PostgreSQL. Synthetic data only.

Mutation: remove migration 0026 (each plan is a scan and a sort)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from brain.core import content_ledger
from brain.core.content_check import CHECK_PAGE

ROWS = 100_000


def nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [plan, *(node for child in plan.get("Plans", []) for node in nodes(child))]


@pytest.mark.parametrize("after", ["", "8" * 64], ids=["first", "middle"])
def test_a_page_is_an_index_scan_without_a_sort(
    pg_conn: psycopg.Connection[tuple[object, ...]], after: str
) -> None:
    collation = pg_conn.execute(
        "SELECT datcollate FROM pg_database WHERE datname = current_database()"
    ).fetchone()
    assert collation is not None
    assert collation[0] not in ("C", "POSIX")  # there the primary key would serve the page
    pg_conn.execute(
        "INSERT INTO content_objects (content_hash, size, media_type) "
        "SELECT encode(sha256(g::text::bytea), 'hex'), 1, 'text/plain' "
        "FROM generate_series(1, %s) g",
        (ROWS,),
    )
    pg_conn.execute("ANALYZE content_objects")
    row = pg_conn.execute(
        ("EXPLAIN (FORMAT JSON) " + content_ledger._PAGE).encode(),
        (datetime.now(UTC), after, CHECK_PAGE),
    ).fetchone()
    assert row is not None
    found = nodes(row[0][0]["Plan"])  # type: ignore[index]  # the JSON of the plan
    assert [(node["Node Type"], node.get("Index Name")) for node in found] == [
        ("Limit", None),
        ("Index Scan", "content_objects_hash_c_idx"),
    ]
