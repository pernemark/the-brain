"""Migration 0007 (M02-6 criteria 1 and 4, amendments M02-8 1, M02-11 1) on real PostgreSQL: the
``coverage_items`` table, its constraints, the ``coverage_counts`` view and the backfill.
Synthetic data only."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.catalog.helpers import (
    Conn,
    new_asset,
    new_collection,
    new_source,
    scalar,
    sha,
    violates,
)

STATES = ("discovered", "indexed", "stale", "denied", "skipped", "failed")
INSERT = (
    "INSERT INTO coverage_items (asset_id, source_id, collection_id, state, reason, updated_at) "
    "VALUES (%s, %s, %s, %s, %s, now())"
)


def cover(
    conn: Conn,
    source: UUID,
    asset: UUID,
    state: str,
    reason: str | None = None,
    collection: UUID | None = None,
) -> None:
    conn.execute(INSERT, (asset, source, collection, state, reason))


def asset_in(conn: Conn, source: UUID, ext: str, collection: UUID | None = None) -> UUID:
    return new_asset(conn, source, ext, collection)


def counts(conn: Conn, source: UUID) -> dict[UUID | None, tuple[int, ...]]:
    rows = conn.execute(
        "SELECT collection_id, discovered, indexed, stale, denied, skipped, failed, total "
        "FROM coverage_counts WHERE source_id = %s",
        (source,),
    ).fetchall()
    return {
        None if row[0] is None else UUID(str(row[0])): tuple(int(str(n)) for n in row[1:])
        for row in rows
    }


def test_the_table_and_the_view_have_the_specified_columns(pg_conn: Conn) -> None:
    def columns(table: str) -> list[str]:
        rows = pg_conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = %s "
            "ORDER BY ordinal_position",
            (table,),
        ).fetchall()
        return [str(row[0]) for row in rows]

    assert columns("coverage_items") == [
        "asset_id",
        "source_id",
        "collection_id",
        "state",
        "reason",
        "updated_at",
    ]
    assert columns("coverage_counts") == [
        "source_id",
        "collection_id",
        "discovered",
        "indexed",
        "stale",
        "denied",
        "skipped",
        "failed",
        "total",
    ]
    key = pg_conn.execute(
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a "
        "ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey) "
        "WHERE i.indrelid = 'coverage_items'::regclass AND i.indisprimary"
    ).fetchall()
    assert key == [("asset_id",)]


def test_a_state_outside_the_six_is_refused_and_each_of_the_six_is_accepted(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    for number, state in enumerate(STATES):
        reason = "code" if state in ("denied", "skipped", "failed", "stale") else None
        cover(pg_conn, source, asset_in(pg_conn, source, f"a{number}"), state, reason)
    violates(
        pg_conn,
        "coverage_items_state_check",
        INSERT,
        (asset_in(pg_conn, source, "x"), source, None, "deleted", None),
    )


@pytest.mark.parametrize("state", ["denied", "skipped", "failed"])
def test_a_reason_is_required_for_denied_skipped_and_failed(pg_conn: Conn, state: str) -> None:
    source = new_source(pg_conn)
    asset = asset_in(pg_conn, source, "a")
    violates(pg_conn, "coverage_items_reason_required", INSERT, (asset, source, None, state, None))
    cover(pg_conn, source, asset, state, "reason-code")


@pytest.mark.parametrize("state", ["discovered", "indexed"])
def test_discovered_and_indexed_carry_no_reason(pg_conn: Conn, state: str) -> None:
    source = new_source(pg_conn)
    asset = asset_in(pg_conn, source, "a")
    violates(pg_conn, "coverage_items_reason_absent", INSERT, (asset, source, None, state, "x"))
    cover(pg_conn, source, asset, state)


def test_a_reason_is_never_blank_or_long(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    asset = asset_in(pg_conn, source, "a")
    for bad in ("", "   ", "x" * 201):
        violates(
            pg_conn, "coverage_items_reason_clean", INSERT, (asset, source, None, "failed", bad)
        )
    cover(pg_conn, source, asset, "failed", "x" * 200)


def test_each_asset_has_exactly_one_row(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    asset = asset_in(pg_conn, source, "a")
    cover(pg_conn, source, asset, "indexed")
    violates(pg_conn, "coverage_items_pkey", INSERT, (asset, source, None, "stale", "x"))


def test_a_row_cannot_name_another_source_or_a_collection_of_another_source(
    pg_conn: Conn,
) -> None:
    one, other = new_source(pg_conn), new_source(pg_conn)
    asset = asset_in(pg_conn, one, "a")
    violates(pg_conn, "coverage_items_asset_fk", INSERT, (asset, other, None, "indexed", None))
    foreign = new_collection(pg_conn, other)
    violates(
        pg_conn, "coverage_items_collection_fk", INSERT, (asset, one, foreign, "indexed", None)
    )
    violates(
        pg_conn,
        "coverage_items_asset_fk",
        INSERT,
        (UUID(int=7), one, None, "indexed", None),
    )


def test_deleting_an_asset_removes_its_row(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    asset = asset_in(pg_conn, source, "a")
    cover(pg_conn, source, asset, "indexed")
    pg_conn.execute("DELETE FROM assets WHERE id = %s", (asset,))
    assert (
        scalar(pg_conn, "SELECT count(*) FROM coverage_items WHERE source_id = %s", (source,)) == 0
    )


# --- the view (criterion 4, amendment M02-8 1) ----------------------------------------------


def test_the_view_counts_each_state_per_collection_with_a_total(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    one, two = new_collection(pg_conn, source, "c1"), new_collection(pg_conn, source, "c2")
    plan = [
        (one, "indexed", None),
        (one, "indexed", None),
        (one, "stale", "newer_revision"),
        (one, "denied", "denied"),
        (two, "failed", "ConnectorError"),
        (two, "skipped", "max_item_bytes"),
        (two, "discovered", None),
    ]
    for number, (collection, state, reason) in enumerate(plan):
        asset = asset_in(pg_conn, source, f"a{number}", collection)
        cover(pg_conn, source, asset, state, reason, collection)
    assert counts(pg_conn, source) == {
        one: (0, 2, 1, 1, 0, 0, 4),
        two: (1, 0, 0, 0, 1, 1, 3),
    }


def test_an_asset_without_a_collection_is_its_own_group_and_never_dropped(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    collection = new_collection(pg_conn, source)
    cover(pg_conn, source, asset_in(pg_conn, source, "a", collection), "indexed", None, collection)
    cover(pg_conn, source, asset_in(pg_conn, source, "b"), "indexed")
    cover(pg_conn, source, asset_in(pg_conn, source, "c"), "failed", "ConnectorError")
    assert counts(pg_conn, source) == {
        collection: (0, 1, 0, 0, 0, 0, 1),
        None: (0, 1, 0, 0, 0, 1, 2),
    }


def test_a_deleted_asset_is_in_no_count_even_with_a_row(pg_conn: Conn) -> None:
    """The view selects only live assets (standing rule 2): a stray row is never counted."""
    source = new_source(pg_conn)
    live, gone = asset_in(pg_conn, source, "live"), asset_in(pg_conn, source, "gone")
    cover(pg_conn, source, live, "indexed")
    cover(pg_conn, source, gone, "indexed")
    pg_conn.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", (gone,))
    assert counts(pg_conn, source) == {None: (0, 1, 0, 0, 0, 0, 1)}
    pg_conn.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", (live,))
    assert counts(pg_conn, source) == {}


def test_a_live_asset_without_a_row_is_in_the_total_but_in_no_state(pg_conn: Conn) -> None:
    """A gap is visible: the six counts sum to less than the total."""
    source = new_source(pg_conn)
    cover(pg_conn, source, asset_in(pg_conn, source, "a"), "indexed")
    asset_in(pg_conn, source, "b")
    assert counts(pg_conn, source) == {None: (0, 1, 0, 0, 0, 0, 2)}


def test_counts_are_per_source(pg_conn: Conn) -> None:
    one, other = new_source(pg_conn), new_source(pg_conn)
    cover(pg_conn, one, asset_in(pg_conn, one, "a"), "indexed")
    cover(pg_conn, other, asset_in(pg_conn, other, "a"), "failed", "x")
    cover(pg_conn, other, asset_in(pg_conn, other, "b"), "failed", "x")
    assert counts(pg_conn, one) == {None: (0, 1, 0, 0, 0, 0, 1)}
    assert counts(pg_conn, other) == {None: (0, 0, 0, 0, 0, 2, 2)}


# --- the migration on existing data ----------------------------------------------------------


def test_the_migration_gives_existing_live_assets_the_state_their_catalog_says(
    empty_database_url: str, tmp_path: Path
) -> None:
    """Applies 0001 to 0006, writes assets the old schema allowed, then applies 0007."""
    before = tmp_path / "before"
    before.mkdir()
    for path in sorted(MIGRATIONS.glob("000[1-6]_*.sql")):
        shutil.copy(path, before / path.name)
    upgrade(before, empty_database_url)
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        source = conn.execute(
            "INSERT INTO sources (connector_type, name) VALUES ('fake', 's') RETURNING id"
        ).fetchone()
        assert source is not None

        def asset(
            ext: str, statuses: list[str], last: str | None = None, dead: bool = False
        ) -> None:
            row = conn.execute(
                "INSERT INTO assets (source_id, external_id, path, deleted_at) "
                "VALUES (%s, %s, 'p', CASE WHEN %s THEN now() END) RETURNING id",
                (source[0], ext, dead),
            ).fetchone()
            assert row is not None
            current = None
            for number, status in enumerate(statuses):
                hash_ = sha(f"{ext}{number}") if status == "fetched" else None
                reason = None if status == "fetched" else f"{status}-code"
                made = conn.execute(
                    "INSERT INTO asset_revisions (asset_id, source_revision, crawl_status, "
                    "content_hash, reason) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                    (row[0], f"r{number}", status, hash_, reason),
                ).fetchone()
                assert made is not None
                current = made[0]
            conn.execute(
                "UPDATE assets SET current_revision_id = %s WHERE id = %s", (current, row[0])
            )
            if last is not None:
                conn.execute(
                    "INSERT INTO asset_changes (asset_id, kind, change_key) VALUES (%s, %s, 'k')",
                    (row[0], last),
                )

        asset("fetched", ["fetched"])
        asset("fetched-then-failed", ["fetched", "failed"])
        asset("denied", ["denied"])
        asset("skipped", ["skipped"])
        asset("failed", ["failed"])
        asset("no-revision-failed", [], last="failed")
        asset("no-revision", [], last="added")
        asset("deleted", ["fetched"], dead=True)
    shutil.copy(next(MIGRATIONS.glob("0007_*.sql")), before / "0007_coverage.sql")
    upgrade(before, empty_database_url)
    with psycopg.connect(empty_database_url) as conn:
        found: dict[str, Any] = {
            row[0]: (row[1], row[2])
            for row in conn.execute(
                "SELECT a.external_id, c.state, c.reason FROM coverage_items c "
                "JOIN assets a ON a.id = c.asset_id"
            ).fetchall()
        }
        total = scalar_count(conn)
    assert found == {
        "fetched": ("indexed", None),
        "fetched-then-failed": ("failed", "failed-code"),
        "denied": ("denied", "denied-code"),
        "skipped": ("skipped", "skipped-code"),
        "failed": ("failed", "failed-code"),
        "no-revision-failed": ("failed", "unrecorded"),
        "no-revision": ("discovered", None),
    }  # the deleted asset has no row
    assert total == 7


def scalar_count(conn: psycopg.Connection[Any]) -> int:
    row = conn.execute("SELECT sum(total) FROM coverage_counts").fetchone()
    assert row is not None
    return int(row[0])
