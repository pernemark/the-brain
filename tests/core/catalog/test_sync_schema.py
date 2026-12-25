"""Migration 0006 (M02-5 criterion 2, amendments M01-9 4, 6, 8f, M02-10 6, M02-11 3) on real
PostgreSQL: the sync tables, the revision reason, the ``failed`` kind, append-only evidence,
the expired-lease index, and ``evidence.record_unreadable``."""

from __future__ import annotations

import asyncio
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import assets, evidence
from brain.core.catalog.assets import Change
from brain.core.catalog.errors import InvalidInput, UnknownAsset
from brain.core.catalog.revisions import RevisionInput
from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import (
    Conn,
    new_asset,
    new_source,
    scalar,
    sha,
    violates,
)

pytestmark = pytest.mark.anyio

# --- the sync tables ------------------------------------------------------------------------


def columns(conn: Conn, table: str) -> list[str]:
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = %s "
        "ORDER BY ordinal_position",
        (table,),
    ).fetchall()
    return [str(row[0]) for row in rows]


def test_the_sync_tables_have_the_specified_columns(pg_conn: Conn) -> None:
    assert columns(pg_conn, "sync_checkpoints") == [
        "source_id",
        "checkpoint",
        "updated_at",
        "pass_partial",  # migration 0018 (M10-10)
    ]
    assert columns(pg_conn, "sync_runs") == [
        "id",
        "source_id",
        "kind",
        "job_key",
        "started_at",
        "finished_at",
        "status",
        "counts",
        "job_attempt",  # migration 0010 (M12-9)
        "fetched_bytes",  # migration 0023 (M12-21)
    ]


def test_a_checkpoint_row_holds_null_or_a_json_string(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    pg_conn.execute(
        "INSERT INTO sync_checkpoints (source_id, checkpoint, updated_at) VALUES (%s, NULL, now())",
        (source,),
    )
    other = new_source(pg_conn)
    pg_conn.execute(
        "INSERT INTO sync_checkpoints (source_id, checkpoint, updated_at) "
        "VALUES (%s, '\"37\"'::jsonb, now())",
        (other,),
    )
    for bad in ("'null'::jsonb", "'{}'::jsonb", "'5'::jsonb", "'[]'::jsonb"):
        third = new_source(pg_conn)
        violates(
            pg_conn,
            "sync_checkpoints_is_string",
            "INSERT INTO sync_checkpoints (source_id, checkpoint, updated_at) "
            f"VALUES (%s, {bad}, now())",
            (third,),
        )


def test_a_checkpoint_needs_its_source_and_is_one_per_source(pg_conn: Conn) -> None:
    violates(
        pg_conn,
        "sync_checkpoints_source_fk",
        "INSERT INTO sync_checkpoints (source_id, updated_at) VALUES (%s, now())",
        (uuid4(),),
    )
    source = new_source(pg_conn)
    pg_conn.execute(
        "INSERT INTO sync_checkpoints (source_id, updated_at) VALUES (%s, now())", (source,)
    )
    violates(
        pg_conn,
        "sync_checkpoints_pkey",
        "INSERT INTO sync_checkpoints (source_id, updated_at) VALUES (%s, now())",
        (source,),
    )


def run_row(conn: Conn, source: UUID, **values: Any) -> None:
    fields = {"kind": "incremental", "status": "running", "finished_at": None, **values}
    conn.execute(
        "INSERT INTO sync_runs (source_id, kind, job_key, started_at, finished_at, status) "
        "VALUES (%s, %s, %s, now(), %s, %s)",
        (source, fields["kind"], fields.get("job_key"), fields["finished_at"], fields["status"]),
    )


def test_sync_run_checks(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    for kind in ("backfill", "incremental", "reconcile"):
        run_row(pg_conn, source, kind=kind)
    violates(
        pg_conn,
        "sync_runs_kind_check",
        "INSERT INTO sync_runs (source_id, kind, started_at) VALUES (%s, 'full', now())",
        (source,),
    )
    violates(
        pg_conn,
        "sync_runs_status_check",
        "INSERT INTO sync_runs (source_id, kind, started_at, status, finished_at) "
        "VALUES (%s, 'backfill', now(), 'ok', now())",
        (source,),
    )
    violates(
        pg_conn,
        "sync_runs_finished_when_not_running",
        "INSERT INTO sync_runs (source_id, kind, started_at, status) "
        "VALUES (%s, 'backfill', now(), 'succeeded')",
        (source,),
    )
    violates(
        pg_conn,
        "sync_runs_finished_when_not_running",
        "INSERT INTO sync_runs (source_id, kind, started_at, status, finished_at) "
        "VALUES (%s, 'backfill', now(), 'running', now())",
        (source,),
    )
    violates(
        pg_conn,
        "sync_runs_counts_is_object",
        "INSERT INTO sync_runs (source_id, kind, started_at, counts) "
        "VALUES (%s, 'backfill', now(), '[]')",
        (source,),
    )
    violates(
        pg_conn,
        "sync_runs_source_fk",
        "INSERT INTO sync_runs (source_id, kind, started_at) VALUES (%s, 'backfill', now())",
        (uuid4(),),
    )


def test_a_reconcile_job_key_is_unique_but_a_sync_job_key_may_repeat(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    run_row(pg_conn, source, kind="reconcile", job_key="reconcile:a:1")
    run_row(pg_conn, source, kind="reconcile", job_key="reconcile:a:2")
    run_row(pg_conn, source, kind="incremental", job_key="sync:a:1")
    run_row(pg_conn, source, kind="incremental", job_key="sync:a:1")  # one row per attempt
    violates(
        pg_conn,
        "sync_runs_reconcile_job_key",
        "INSERT INTO sync_runs (source_id, kind, job_key, started_at) "
        "VALUES (%s, 'reconcile', 'reconcile:a:1', now())",
        (source,),
    )


# --- asset_changes kind failed (amendment M01-9 8f) -------------------------------------------


def test_the_change_kind_constraint_has_its_name_and_seven_values(pg_conn: Conn) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    kinds = ("added", "changed", "deleted", "restored", "ignored", "failed")
    for number, kind in enumerate(kinds):
        pg_conn.execute(
            "INSERT INTO asset_changes (asset_id, kind, change_key) VALUES (%s, %s, %s)",
            (asset, kind, f"k{number}"),
        )
    pg_conn.execute(
        "INSERT INTO asset_changes (asset_id, kind, change_key, old_path, new_path) "
        "VALUES (%s, 'renamed', 'k-r', 'a', 'b')",
        (asset,),
    )
    violates(
        pg_conn,
        "asset_changes_kind_check",
        "INSERT INTO asset_changes (asset_id, kind, change_key) VALUES (%s, 'purged', 'k-x')",
        (asset,),
    )
    # The rename rule is untouched.
    violates(
        pg_conn,
        "asset_changes_rename_has_both_paths",
        "INSERT INTO asset_changes (asset_id, kind, change_key) VALUES (%s, 'renamed', 'k-y')",
        (asset,),
    )


# --- asset_revisions.reason (amendment M01-9 6) ------------------------------------------------


def test_the_reason_column_is_null_exactly_when_the_revision_is_fetched(pg_conn: Conn) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    insert = (
        "INSERT INTO asset_revisions "
        "(asset_id, source_revision, crawl_status, content_hash, reason) "
        "VALUES (%s, %s, %s, %s, %s)"
    )
    pg_conn.execute(insert, (asset, "ok-1", "fetched", sha("a"), None))
    pg_conn.execute(insert, (asset, "ok-2", "denied", None, "denied"))
    violates(
        pg_conn,
        "asset_revisions_reason_iff_not_fetched",
        insert,
        (asset, "bad-1", "fetched", sha("b"), "oops"),
    )
    violates(
        pg_conn,
        "asset_revisions_reason_iff_not_fetched",
        insert,
        (asset, "bad-2", "failed", None, None),
    )
    violates(
        pg_conn,
        "asset_revisions_reason_not_blank",
        insert,
        (asset, "bad-3", "skipped", None, "  "),
    )


def test_the_migration_gives_existing_non_fetched_rows_the_reason_unrecorded(
    empty_database_url: str, tmp_path: Path
) -> None:
    """Applies 0001 to 0005, writes the rows the old schema allowed, then applies 0006."""
    before = tmp_path / "before"
    before.mkdir()
    for path in sorted(MIGRATIONS.glob("000[1-5]_*.sql")):
        shutil.copy(path, before / path.name)
    upgrade(before, empty_database_url)
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        source = conn.execute(
            "INSERT INTO sources (connector_type, name) VALUES ('fake', 's') RETURNING id"
        ).fetchone()
        assert source is not None
        asset = conn.execute(
            "INSERT INTO assets (source_id, external_id, path) VALUES (%s, 'a', 'p') RETURNING id",
            (source[0],),
        ).fetchone()
        assert asset is not None
        for number, status in enumerate(("failed", "denied", "skipped")):
            conn.execute(
                "INSERT INTO asset_revisions (asset_id, source_revision, crawl_status) "
                "VALUES (%s, %s, %s)",
                (asset[0], f"r{number}", status),
            )
        conn.execute(
            "INSERT INTO asset_revisions (asset_id, source_revision, crawl_status, content_hash) "
            "VALUES (%s, 'rf', 'fetched', %s)",
            (asset[0], sha("f")),
        )
    shutil.copy(next(MIGRATIONS.glob("0006_*.sql")), before / "0006_sync.sql")
    upgrade(before, empty_database_url)
    with psycopg.connect(empty_database_url) as conn:
        found: dict[str, Any] = dict(
            conn.execute("SELECT source_revision, reason FROM asset_revisions").fetchall()
        )
    assert found == {"r0": "unrecorded", "r1": "unrecorded", "r2": "unrecorded", "rf": None}


async def test_revision_reason_is_recorded_updated_with_the_status_and_cleared_on_fetch(
    aconn: AConn, source_id: UUID
) -> None:
    def failed(reason: str) -> RevisionInput:
        return RevisionInput("rev-1", crawl_status="failed", reason=reason)

    async def one(source_revision: str = "rev-1") -> tuple[Any, ...]:
        cursor = await aconn.execute(
            "SELECT r.crawl_status, r.reason, r.content_hash FROM asset_revisions r "
            "JOIN assets a ON a.id = r.asset_id "
            "WHERE a.source_id = %s AND r.source_revision = %s",
            (source_id, source_revision),
        )
        row = await cursor.fetchone()
        assert row is not None
        return tuple(row)

    def change(key: str, revision: RevisionInput) -> Change:
        return Change(source_id, "doc-1", "added", key, path="docs/a.md", revision=revision)

    await assets.apply_change(aconn, change("c1", failed("ConnectorError")))
    assert await one() == ("failed", "ConnectorError", None)
    await assets.apply_change(
        aconn, change("c2", RevisionInput("rev-1", crawl_status="denied", reason="denied"))
    )
    assert await one() == ("denied", "denied", None)  # status and reason change together
    await assets.apply_change(aconn, change("c3", RevisionInput("rev-1", content_hash=sha("x"))))
    assert await one() == ("fetched", None, sha("x"))  # a fetched observation clears the reason
    await assets.apply_change(aconn, change("c4", failed("ConnectorError")))
    assert await one() == ("fetched", None, sha("x"))  # never downgraded: still fetched, no reason


@pytest.mark.parametrize(
    "bad",
    [
        {"crawl_status": "failed"},  # no reason
        {"crawl_status": "denied", "reason": ""},
        {"crawl_status": "skipped", "reason": "   "},
        {"crawl_status": "failed", "reason": 7},
        {"crawl_status": "failed", "reason": "x" * 201},
        {"crawl_status": "failed", "reason": "a\x00b"},
        {"crawl_status": "fetched", "content_hash": "0" * 64, "reason": "oops"},
    ],
)
def test_revision_input_reason_rules(bad: dict[str, Any]) -> None:
    with pytest.raises(InvalidInput):
        RevisionInput("rev-1", **bad)


def test_a_str_subclass_is_not_a_reason() -> None:
    class Code(str):
        pass

    with pytest.raises(InvalidInput):
        RevisionInput("rev-1", crawl_status="failed", reason=Code("code"))


# --- evidence is append-only (amendment M02-10 6) ---------------------------------------------


async def an_asset_with_evidence(aconn: AConn, source_id: UUID) -> tuple[UUID, UUID]:
    applied = await assets.apply_change(
        aconn, Change(source_id, "doc-1", "added", "c1", path="docs/a.md")
    )
    assert applied.asset_id is not None
    recorded = await evidence.record(
        aconn, applied.asset_id, "known", ["fake:group/a"], datetime.now(UTC) - timedelta(minutes=1)
    )
    return applied.asset_id, recorded.id


@pytest.mark.parametrize(
    ("assignment", "value"),
    [
        ("status", "unknown"),
        ("principals", []),
        ("read_at", datetime(2020, 1, 1, tzinfo=UTC)),
        ("recorded_at", datetime(2020, 1, 1, tzinfo=UTC)),
        ("asset_id", None),
        ("id", None),
    ],
)
async def test_an_update_of_any_column_of_an_evidence_row_raises_and_changes_nothing(
    aconn: AConn, source_id: UUID, assignment: str, value: Any
) -> None:
    asset_id, evidence_id = await an_asset_with_evidence(aconn, source_id)
    cursor = await aconn.execute(
        "SELECT status, principals, read_at, recorded_at FROM permission_evidence WHERE id = %s",
        (evidence_id,),
    )
    before = await cursor.fetchone()
    if value is None:
        value = asset_id if assignment == "asset_id" else uuid4()
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation) as info:
        await aconn.execute(
            f"UPDATE permission_evidence SET {assignment} = %s WHERE id = %s",
            (value, evidence_id),
        )
    assert "append-only" in str(info.value)
    cursor = await aconn.execute(
        "SELECT status, principals, read_at, recorded_at FROM permission_evidence WHERE id = %s",
        (evidence_id,),
    )
    assert await cursor.fetchone() == before


async def test_evidence_can_still_be_added_and_removed_with_its_asset(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id, _ = await an_asset_with_evidence(aconn, source_id)
    await evidence.record(
        aconn, asset_id, "known", ["fake:group/b"], datetime.now(UTC) - timedelta(seconds=5)
    )
    cursor = await aconn.execute(
        "SELECT count(*) FROM permission_evidence WHERE asset_id = %s", (asset_id,)
    )
    assert await cursor.fetchone() == (2,)
    # Deleting the asset removes its history (purge is M12); the trigger does not block DELETE.
    await aconn.execute("UPDATE assets SET current_evidence_id = NULL WHERE id = %s", (asset_id,))
    await aconn.execute("DELETE FROM assets WHERE id = %s", (asset_id,))
    cursor = await aconn.execute(
        "SELECT count(*) FROM permission_evidence WHERE asset_id = %s", (asset_id,)
    )
    assert await cursor.fetchone() == (0,)


# --- the expired-lease index (amendment M02-11 3) ---------------------------------------------


def test_the_expired_lease_index_exists_with_its_predicate(pg_conn: Conn) -> None:
    definition = scalar(
        pg_conn, "SELECT indexdef FROM pg_indexes WHERE indexname = 'jobs_expired_lease_idx'"
    )
    assert "ON public.jobs" in definition
    assert "(lease_until)" in definition
    assert "state = 'running'" in definition


# --- evidence.record_unreadable (amendment M01-9 4) --------------------------------------------


async def current(aconn: AConn, asset_id: UUID) -> tuple[Any, ...]:
    cursor = await aconn.execute(
        "SELECT e.status, e.principals, e.read_at FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id WHERE a.id = %s",
        (asset_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    return tuple(row)


async def test_unreadable_evidence_is_current_when_nothing_is(
    aconn: AConn, source_id: UUID
) -> None:
    applied = await assets.apply_change(
        aconn, Change(source_id, "doc-1", "added", "c1", path="docs/a.md")
    )
    assert applied.asset_id is not None
    now = datetime.now(UTC) - timedelta(minutes=2)
    recorded = await evidence.record_unreadable(aconn, applied.asset_id, "unknown", now)
    assert recorded.is_current
    assert await current(aconn, applied.asset_id) == ("unknown", [], now)


async def test_a_connector_read_ahead_of_the_platform_clock_does_not_outlive_a_failure(
    aconn: AConn, source_id: UUID
) -> None:
    """A grant whose connector read_at is later than the platform clock, then PermissionUnknown:
    the unknown row is current, because its read_at is max(now, the grant's)."""
    asset_id, grant_id = await an_asset_with_evidence(aconn, source_id)
    grant_read_at = (await current(aconn, asset_id))[2]
    clock_behind = grant_read_at - timedelta(hours=1)
    recorded = await evidence.record_unreadable(aconn, asset_id, "unknown", clock_behind)
    assert recorded.is_current
    assert recorded.id != grant_id
    status, principals, read_at = await current(aconn, asset_id)
    assert (status, principals) == ("unknown", [])
    assert read_at == grant_read_at  # the maximum, not the platform clock
    # And again with the error status.
    await evidence.record_unreadable(aconn, asset_id, "error", clock_behind)
    assert (await current(aconn, asset_id))[0] == "error"


async def test_two_concurrent_writers_leave_the_unreadable_row_current(
    aconn: AConn, source_id: UUID, connect: Any
) -> None:
    """A grant whose connector read_at is fixed before the clock value the error uses, and the
    error, written at once: the error row is current whichever commits first."""
    first, second = await connect(), await connect()
    for number in range(15):
        applied = await assets.apply_change(
            aconn, Change(source_id, f"doc-{number}", "added", "c1", path="docs/a.md")
        )
        assert applied.asset_id is not None
        grant_at = datetime.now(UTC) - timedelta(minutes=5)
        clock = grant_at + timedelta(minutes=1)  # the error's now is after the grant's read_at
        calls = [
            evidence.record(first, applied.asset_id, "known", ["fake:group/a"], grant_at),
            evidence.record_unreadable(second, applied.asset_id, "error", clock),
        ]
        if number % 2:
            calls.reverse()
        await asyncio.gather(*calls)
        status, principals, _ = await current(aconn, applied.asset_id)
        assert (status, principals) == ("error", [])


async def test_unreadable_evidence_refuses_known_future_and_unknown_assets(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id, _ = await an_asset_with_evidence(aconn, source_id)
    with pytest.raises(InvalidInput):
        await evidence.record_unreadable(aconn, asset_id, "known", datetime.now(UTC))
    with pytest.raises(InvalidInput):
        await evidence.record_unreadable(aconn, asset_id, "bogus", datetime.now(UTC))
    with pytest.raises(InvalidInput):
        await evidence.record_unreadable(
            aconn, asset_id, "unknown", datetime.now(UTC) + timedelta(hours=1)
        )
    with pytest.raises(InvalidInput):
        await evidence.record_unreadable(aconn, asset_id, "unknown", datetime(2030, 1, 1))
    with pytest.raises(UnknownAsset):
        await evidence.record_unreadable(aconn, uuid4(), "unknown", datetime.now(UTC))
    assert (await current(aconn, asset_id))[0] == "known"


async def test_record_unreadable_does_not_call_through_record(
    aconn: AConn, source_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A test that makes ``evidence.record`` raise can still record unreadable evidence."""
    asset_id, _ = await an_asset_with_evidence(aconn, source_id)

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("evidence.record is patched in this test")

    monkeypatch.setattr(evidence, "record", broken)
    await evidence.record_unreadable(aconn, asset_id, "error", datetime.now(UTC))
    assert (await current(aconn, asset_id))[0] == "error"


async def test_asset_changes_have_an_increasing_sequence_within_one_transaction(
    aconn: AConn, source_id: UUID
) -> None:
    async with aconn.transaction():
        cursor = await aconn.execute(
            "INSERT INTO assets (source_id, external_id, path) VALUES (%s, 'seq', 'seq') "
            "RETURNING id",
            (source_id,),
        )
        row = await cursor.fetchone()
        assert row is not None
        for key in ("k1", "k2", "k3"):
            await aconn.execute(
                "INSERT INTO asset_changes (asset_id, kind, change_key) VALUES (%s, 'changed', %s)",
                (row[0], key),
            )
    cursor = await aconn.execute(
        "SELECT change_key FROM asset_changes WHERE asset_id = %s ORDER BY seq", (row[0],)
    )
    assert [r[0] for r in await cursor.fetchall()] == ["k1", "k2", "k3"]
    with pytest.raises(psycopg.errors.GeneratedAlways):
        await aconn.execute("UPDATE asset_changes SET seq = 1 WHERE asset_id = %s", (row[0],))


async def test_the_sequence_of_the_changes_gives_one_number_at_a_time(aconn: AConn) -> None:
    """A connection that took several numbers ahead would log a later change under a lower one, and
    ``snapshot.seen_to`` would take it for one that the snapshot saw."""
    cursor = await aconn.execute(
        "SELECT cache_size, increment_by, cycle FROM pg_sequences "
        "WHERE format('%%I.%%I', schemaname, sequencename) = "
        "pg_get_serial_sequence('asset_changes', 'seq')",
        (),
    )
    assert await cursor.fetchall() == [(1, 1, False)]
