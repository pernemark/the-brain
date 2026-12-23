"""The catalog reads behind the view, on real PostgreSQL (M04-15 criteria 2, 3, 6, 10).

Synthetic data only.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.core.catalog import assets, failures, known, sources
from brain.core.catalog.revisions import RevisionInput
from brain.core.connector_api import MAX_KNOWN_LOOKUP, KnownItem
from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.maintenance_support import Db

pytestmark = pytest.mark.anyio

HASH = "a" * 64


async def apply(db: Db, ext: str, kind: str, key: str, **fields: Any) -> None:
    await assets.apply_change(db.conn, assets.Change(db.source_id, ext, kind, key, **fields))


def fetched(revision: str) -> RevisionInput:
    return RevisionInput(revision, "fetched", content_hash=HASH)


async def populate(db: Db) -> None:
    await apply(db, "live", "added", "k1", path="live.txt", revision=fetched("r1"))
    await apply(db, "renamed", "added", "k1", path="old.txt", revision=fetched("r1"))
    await apply(db, "renamed", "renamed", "k2", path="new.txt")
    await apply(db, "gone", "added", "k1", path="gone.txt", revision=fetched("r1"))
    await apply(db, "gone", "deleted", "k2")
    await apply(db, "gone", "changed", "k3-stale", path="gone.txt")  # logged `ignored`
    await apply(db, "tomb", "deleted", "k1")
    await apply(db, "bad", "added", "k1", path="bad.txt", revision=fetched("r1"))
    await failures.record_failed(
        db.conn,
        db.source_id,
        "bad",
        "k2",
        path="bad.txt",
        reason="ConnectorError",
        source_revision="r2",
    )
    async with db.conn.transaction():  # two changes in one transaction: one `observed_at`
        await apply(db, "twice", "added", "k1", path="twice.txt", revision=fetched("r1"))
        await apply(db, "twice", "changed", "k2", path="twice.txt", revision=fetched("r2"))


EXPECTED = {
    "live": KnownItem("live", "live.txt", False, "r1", "k1"),
    "renamed": KnownItem("renamed", "new.txt", False, "r1", "k2"),
    "gone": KnownItem("gone", "gone.txt", True, "r1", "k2"),
    "tomb": KnownItem("tomb", "tomb", True, None, "k1"),
    "bad": KnownItem("bad", "bad.txt", False, "r2", "k2"),
    "twice": KnownItem("twice", "twice.txt", False, "r2", "k2"),
}


async def test_lookup_gives_each_held_item_and_no_other(mdb: Db) -> None:
    await populate(mdb)
    found = await known.lookup(mdb.conn, mdb.source_id, [*EXPECTED, "absent"])
    assert found == EXPECTED


async def test_the_latest_change_is_by_seq_never_by_observed_at(mdb: Db) -> None:
    await populate(mdb)
    await mdb.conn.execute(
        "UPDATE asset_changes SET observed_at = observed_at + interval '1 day' "
        "WHERE change_key = 'k1' AND asset_id = "
        "(SELECT id FROM assets WHERE external_id = 'twice')"
    )
    found = await known.lookup(mdb.conn, mdb.source_id, ["twice"])
    assert found["twice"].change_key == "k2"


async def test_lookup_accepts_the_bound_and_reads_duplicates_once(mdb: Db) -> None:
    await apply(mdb, "a", "added", "k1", path="a.txt")
    source_id = mdb.source_id
    ids = ["a"] + [f"i{n}" for n in range(MAX_KNOWN_LOOKUP - 1)]
    assert len(ids) == MAX_KNOWN_LOOKUP
    found = await known.lookup(mdb.conn, source_id, ids)
    assert list(found) == ["a"]
    assert list(await known.lookup(mdb.conn, source_id, ["a"] * MAX_KNOWN_LOOKUP)) == ["a"]


IDS = ["a", "B", "_x", "-x", "a-b", "a_b", "ab", "aB", "Z", "é", "e", "f", "10", "9"]


async def test_pages_give_every_live_item_once_in_code_point_order(mdb: Db) -> None:
    for ext in [*IDS, "zz-deleted"]:
        await apply(mdb, ext, "added", "k1", path=f"{ext}.txt")
    await apply(mdb, "zz-deleted", "deleted", "k2")
    await apply(mdb, "zz-tomb", "deleted", "k1")
    cursor = await mdb.conn.execute("SELECT external_id FROM assets ORDER BY external_id")
    default_order = [r[0] for r in await cursor.fetchall()]
    assert default_order != sorted(default_order), "the test database collation must differ"
    for size in (1, 3, 100):
        found: list[str] = []
        after = None
        while page := await known.live_after(mdb.conn, mdb.source_id, after, size):
            assert len(page) <= size
            found += [item.external_id for item in page]
            after = page[-1].external_id
        assert found == sorted(IDS)


async def test_the_page_uses_the_new_index(mdb: Db) -> None:
    await mdb.conn.execute(
        "INSERT INTO assets (source_id, external_id, path) "
        "SELECT %s, 'i' || n, 'p' || n FROM generate_series(1, 20000) n",
        (mdb.source_id,),
    )
    await mdb.conn.execute("ANALYZE assets")
    for query, params in (
        (known._FIRST, (mdb.source_id, 100)),
        (known._AFTER, (mdb.source_id, "i5", 100)),
    ):
        cursor = await mdb.conn.execute(f"EXPLAIN {query}".encode(), params)
        plan = "\n".join(r[0] for r in await cursor.fetchall())
        assert "assets_source_live_external_idx" in plan, plan
        assert "Sort" not in plan, plan


async def test_one_source_never_sees_anothers_items(mdb: Db) -> None:
    other = (await sources.upsert(mdb.conn, name="other", connector_type="fake")).id
    for source_id, path, revision in ((mdb.source_id, "mine", "r-mine"), (other, "theirs", "r-t")):
        for ext in ("a", "b"):
            await assets.apply_change(
                mdb.conn,
                assets.Change(
                    source_id, ext, "added", f"k-{path}", path=path, revision=fetched(revision)
                ),
            )
    await assets.apply_change(mdb.conn, assets.Change(other, "only-theirs", "added", "k", path="x"))
    found = await known.lookup(mdb.conn, mdb.source_id, ["a", "b", "only-theirs"])
    assert {(i.external_id, i.path, i.source_revision, i.change_key) for i in found.values()} == {
        ("a", "mine", "r-mine", "k-mine"),
        ("b", "mine", "r-mine", "k-mine"),
    }
    page = await known.live_after(mdb.conn, mdb.source_id, None, 100)
    assert [(i.external_id, i.path) for i in page] == [("a", "mine"), ("b", "mine")]
    after = await known.live_after(mdb.conn, mdb.source_id, "a", 100)
    assert [(i.external_id, i.path) for i in after] == [("b", "mine")]


def test_every_statement_of_the_module_is_conditioned_on_the_source() -> None:
    statements = [
        value
        for name, value in vars(known).items()
        if isinstance(value, str) and re.match(r"\s*SELECT ", value) and name != "_SELECT"
    ]
    assert len(statements) == 3
    assert all("WHERE a.source_id = %s" in s for s in statements)


# --- criterion 10: the migration ------------------------------------------------------------


def test_the_migration_applies_on_rows_and_creates_the_partial_index(
    empty_database_url: str, tmp_path: Path
) -> None:
    files = sorted(MIGRATIONS.glob("*.sql"))
    (new,) = [f for f in files if f.name.endswith("_known_items.sql")]
    previous = tmp_path / "previous"
    previous.mkdir()
    for file in files:
        if file.name < new.name:
            shutil.copy(file, previous / file.name)
    upgrade(previous, empty_database_url)
    columns = "SELECT table_name, column_name FROM information_schema.columns ORDER BY 1, 2"
    with psycopg.connect(empty_database_url) as conn:
        conn.execute("INSERT INTO sources (name, connector_type) VALUES ('s', 'fake')")
        conn.execute(
            "INSERT INTO assets (source_id, external_id, path) SELECT id, 'a', 'a' FROM sources"
        )
        conn.commit()
        before = conn.execute(columns).fetchall()
    upto = tmp_path / "upto"  # later migrations may add columns of their own
    upto.mkdir()
    for file in files:
        if file.name <= new.name:
            shutil.copy(file, upto / file.name)
    applied = upgrade(upto, empty_database_url)
    assert new.stem in applied
    with psycopg.connect(empty_database_url) as conn:
        assert conn.execute(columns).fetchall() == before  # no column added
        row = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'assets_source_live_external_idx'"
        ).fetchone()
    assert row is not None
    assert row[0].endswith(
        'ON public.assets USING btree (source_id, external_id COLLATE "C") '
        "WHERE (deleted_at IS NULL)"
    ), row[0]
