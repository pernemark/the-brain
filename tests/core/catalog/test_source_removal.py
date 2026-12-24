"""``source_removal`` and what refuses a removed source (M13-4 criteria 1, 2, 4, 5 and 6), on real
PostgreSQL. A race waits until the server reports the block, never for a time. Synthetic data."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import source_removal, sources
from brain.core.catalog.errors import CatalogError, InvalidInput, SourceConflict, SourceRemoved
from brain.core.catalog.secret_bindings import list_all
from brain.core.catalog.source_removal import remove
from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.catalog.helpers import Conn, new_source, violates
from tests.core.catalog.removal_support import (
    CONFIG,
    WAIT,
    AConn,
    add_asset,
    bind_it,
    kept,
    make_source,
    one,
    open_connections,
    state,
    until_blocked,
)

pytestmark = pytest.mark.anyio
LIVE = (True, False, True)
GONE = (False, True, False)
CHECK = "sources_removed_is_disabled"


# --- criterion 1: the migration ---------------------------------------------------------------


def test_the_migration_applies_to_a_filled_catalog_and_changes_no_source(
    empty_database_url: str, tmp_path: Path
) -> None:
    (own,) = MIGRATIONS.glob("*_source_removal.sql")
    before = tmp_path / "before"
    before.mkdir()
    for path in MIGRATIONS.glob("*.sql"):
        if path.name < own.name:
            shutil.copy(path, before / path.name)
    upgrade(before, empty_database_url)
    columns = (
        "id, connector_type, name, config, schedule, reconcile_schedule, enabled, created_at, "
        "updated_at"
    )
    read = f"SELECT ROW({columns})::text FROM sources ORDER BY name".encode()
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        for name, enabled in (("on", True), ("off", False)):
            conn.execute(
                "INSERT INTO sources (name, connector_type, config, enabled) "
                "VALUES (%s, 'fake', '{\"credential_ref\": \"a_token\"}', %s)",
                (name, enabled),
            )
        conn.execute(
            "INSERT INTO sync_runs (source_id, kind, started_at) "
            "SELECT id, 'backfill', now() FROM sources"
        )
        conn.execute(
            "INSERT INTO source_secret_bindings (source_id, config_digest, secret_names) "
            "SELECT id, repeat('a', 64), '{a_token}' FROM sources"
        )
        rows = conn.execute(read).fetchall()
    shutil.copy(own, before / own.name)
    assert upgrade(before, empty_database_url) == [own.stem]
    with psycopg.connect(empty_database_url) as conn:
        assert conn.execute(read).fetchall() == rows
        assert len(rows) == 2
        assert conn.execute("SELECT DISTINCT removed_at FROM sources").fetchall() == [(None,)]
        for table in (b"sync_runs", b"source_secret_bindings"):
            assert conn.execute(b"SELECT count(*) FROM " + table).fetchall() == [(2,)]


def test_the_schema_refuses_a_removed_source_that_is_enabled(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    violates(pg_conn, CHECK, "UPDATE sources SET removed_at = now() WHERE id = %s", (source,))
    pg_conn.execute(
        "UPDATE sources SET enabled = false, removed_at = now() WHERE id = %s", (source,)
    )
    violates(pg_conn, CHECK, "UPDATE sources SET enabled = true WHERE id = %s", (source,))


# --- criterion 2: remove ----------------------------------------------------------------------


async def test_remove_disables_marks_and_unbinds_and_keeps_the_rest(aconn: AConn) -> None:
    source, other = await make_source(aconn), await make_source(aconn)
    before, untouched = await kept(aconn, source.id), await kept(aconn, other.id)
    assert await state(aconn, source.id) == LIVE

    assert await remove(aconn, source.id) is True

    assert await state(aconn, source.id) == GONE
    assert await kept(aconn, source.id) == before
    stored = await sources.get(aconn, source.id)
    assert stored is not None
    assert stored.removed_at is not None
    assert stored.removed_at == stored.updated_at > source.updated_at
    assert stored == await sources.get_by_name(aconn, source.name)  # an operator can see it
    assert source.id not in {each.id for each in await sources.list_scheduled(aconn)}
    assert await state(aconn, other.id) == LIVE
    assert await kept(aconn, other.id) == untouched


async def test_a_second_removal_changes_nothing(aconn: AConn) -> None:
    source = await make_source(aconn)
    assert await remove(aconn, source.id) is True
    first = await sources.get(aconn, source.id)
    assert await remove(aconn, source.id) is False
    assert await sources.get(aconn, source.id) == first


async def test_a_disabled_source_without_a_binding_is_removed_too(aconn: AConn) -> None:
    created = await sources.upsert(
        aconn, name=f"draft-{uuid4()}", connector_type="fake", enabled=False
    )
    assert await remove(aconn, created.id) is True
    assert await state(aconn, created.id) == GONE


async def test_removing_an_unknown_source_is_refused(aconn: AConn) -> None:
    unknown = uuid4()
    with pytest.raises(InvalidInput, match="does not exist") as info:
        await remove(aconn, unknown)
    assert str(unknown) not in str(info.value)


async def test_a_failing_unbind_leaves_the_source_as_it_was(
    aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await make_source(aconn)

    async def broken(*_: Any) -> bool:
        raise RuntimeError("synthetic fault")

    monkeypatch.setattr(source_removal, "unbind", broken)
    with pytest.raises(RuntimeError, match="synthetic fault"):
        await remove(aconn, source.id)
    assert await state(aconn, source.id) == LIVE


async def test_a_fault_at_the_commit_leaves_the_source_as_it_was(own_database_url: str) -> None:
    """A deferred trigger fails the transaction at its commit, after every statement ran."""
    async with open_connections(own_database_url, 1) as (conn,):
        source = await make_source(conn)
        await conn.execute(
            "CREATE FUNCTION fault() RETURNS trigger LANGUAGE plpgsql AS "
            "$$ BEGIN RAISE EXCEPTION 'synthetic fault'; END $$"
        )
        await conn.execute(
            "CREATE CONSTRAINT TRIGGER fault AFTER UPDATE ON sources DEFERRABLE "
            "INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fault()"
        )
        with pytest.raises(psycopg.errors.RaiseException):
            await remove(conn, source.id)
        assert await state(conn, source.id) == LIVE


# --- criterion 4: no revival ------------------------------------------------------------------


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(
    ("connector_type", "config"),
    [("fake", CONFIG), ("fake", {"base_url": "elsewhere"}), ("other", CONFIG)],
    ids=["the-same", "another-configuration", "another-type"],
)
async def test_upsert_never_revives_a_removed_source(
    aconn: AConn, connector_type: str, config: dict[str, Any], enabled: bool
) -> None:
    source = await make_source(aconn)
    await remove(aconn, source.id)
    before = await one(aconn, "SELECT s::text FROM sources s WHERE id = %s", source.id)
    with pytest.raises(SourceConflict) as info:  # as M12-8 catches it
        await sources.upsert(
            aconn,
            name=source.name,
            connector_type=connector_type,
            config=config,
            schedule="0 0 * * *",
            enabled=enabled,
        )
    assert type(info.value) is SourceRemoved
    assert source.name not in str(info.value)
    after = await one(aconn, "SELECT s::text FROM sources s WHERE id = %s", source.id)
    assert after == before


async def test_another_type_for_a_live_name_is_still_a_plain_conflict(aconn: AConn) -> None:
    source = await make_source(aconn)
    with pytest.raises(SourceConflict) as info:
        await sources.upsert(aconn, name=source.name, connector_type="other")
    assert type(info.value) is SourceConflict


async def test_an_upsert_that_waits_for_a_removal_raises_after_its_commit(
    migrated_database_url: str,
) -> None:
    async with open_connections(migrated_database_url, 3) as (observer, remover, writer):
        source = await make_source(observer)
        async with remover.transaction():
            assert await remove(remover, source.id) is True
            waiting = asyncio.create_task(
                sources.upsert(writer, name=source.name, connector_type="fake", config=CONFIG)
            )
            await until_blocked(observer, writer, remover)
        with pytest.raises(SourceRemoved):
            await asyncio.wait_for(waiting, WAIT)
        assert await state(observer, source.id) == GONE


# --- criterion 5: bind and lock_live ----------------------------------------------------------


async def test_bind_refuses_a_removed_source(aconn: AConn) -> None:
    source = await make_source(aconn, bound=False)
    await remove(aconn, source.id)
    with pytest.raises(InvalidInput, match="was removed"):
        await bind_it(aconn, source)
    assert await state(aconn, source.id) == GONE
    assert source.id not in await list_all(aconn)


async def test_a_bind_that_waits_for_a_removal_is_refused(migrated_database_url: str) -> None:
    async with open_connections(migrated_database_url, 3) as (observer, remover, binder):
        source = await make_source(observer)
        async with remover.transaction():
            await remove(remover, source.id)
            waiting = asyncio.create_task(bind_it(binder, source))
            await until_blocked(observer, binder, remover)
        with pytest.raises(InvalidInput, match="was removed"):
            await asyncio.wait_for(waiting, WAIT)
        assert await state(observer, source.id) == GONE


async def test_a_removal_that_waits_for_a_bind_drops_that_binding(
    migrated_database_url: str,
) -> None:
    async with open_connections(migrated_database_url, 3) as (observer, remover, binder):
        source = await make_source(observer, bound=False)
        async with binder.transaction():
            await bind_it(binder, source)
            waiting = asyncio.create_task(remove(remover, source.id))
            await until_blocked(observer, remover, binder)
        assert await asyncio.wait_for(waiting, WAIT) is True
        assert await state(observer, source.id) == GONE


async def test_two_removals_at_once_remove_once(migrated_database_url: str) -> None:
    async with open_connections(migrated_database_url, 3) as (observer, first, second):
        source = await make_source(observer)
        async with first.transaction():
            assert await remove(first, source.id) is True
            waiting = asyncio.create_task(remove(second, source.id))
            await until_blocked(observer, second, first)
        assert await asyncio.wait_for(waiting, WAIT) is False


async def test_a_removal_waits_while_the_source_is_locked_live(migrated_database_url: str) -> None:
    async with open_connections(migrated_database_url, 3) as (observer, holder, remover):
        source = await make_source(observer)
        async with holder.transaction():
            assert await sources.lock_live(holder, source.id) == source
            waiting = asyncio.create_task(remove(remover, source.id))
            await until_blocked(observer, remover, holder)
            assert await state(observer, source.id) == LIVE
        assert await asyncio.wait_for(waiting, WAIT) is True
        assert await state(observer, source.id) == GONE


async def test_a_lock_that_waits_for_a_removal_is_refused(migrated_database_url: str) -> None:
    async def lock(conn: AConn, source_id: UUID) -> None:
        async with conn.transaction():
            await sources.lock_live(conn, source_id)

    async with open_connections(migrated_database_url, 3) as (observer, remover, holder):
        source = await make_source(observer)
        async with remover.transaction():
            await remove(remover, source.id)
            waiting = asyncio.create_task(lock(holder, source.id))
            await until_blocked(observer, holder, remover)
        with pytest.raises(SourceRemoved):
            await asyncio.wait_for(waiting, WAIT)


async def test_lock_state_holds_the_lock_of_lock_live_and_reads_no_settings(
    migrated_database_url: str,
) -> None:
    """M13-7 decision 12."""
    async with open_connections(migrated_database_url, 3) as (holder, remover, observer):
        source = await make_source(observer)
        async with holder.transaction():
            found = await sources.lock_state(holder, source.id)
            assert found == sources.SourceState(source.id, "fake", True, None)
            waiting = asyncio.create_task(remove(remover, source.id))
            await until_blocked(observer, remover, holder)
            assert await sources.lock_state(holder, uuid4()) is None
        assert await asyncio.wait_for(waiting, WAIT) is True
        with pytest.raises(CatalogError, match="inside a transaction"):
            await sources.lock_state(holder, source.id)
        async with holder.transaction():
            gone = await sources.lock_state(holder, source.id)
        assert gone is not None
        assert (gone.enabled, gone.removed_at is not None) == (False, True)


async def test_lock_live_refuses_removed_unknown_and_no_transaction(
    aconn: AConn, migrated_database_url: str
) -> None:
    source, gone = await make_source(aconn), await make_source(aconn)
    await remove(aconn, gone.id)
    async with aconn.transaction():
        with pytest.raises(SourceRemoved):
            await sources.lock_live(aconn, gone.id)
        with pytest.raises(InvalidInput, match="does not exist"):
            await sources.lock_live(aconn, uuid4())
        assert await sources.lock_live(aconn, source.id) == source
    with pytest.raises(CatalogError, match="inside a transaction"):
        await sources.lock_live(aconn, source.id)
    async with await psycopg.AsyncConnection.connect(migrated_database_url) as idle:
        with pytest.raises(CatalogError, match="inside a transaction"):
            await sources.lock_live(idle, source.id)


# --- criterion 6: a running sync does not hold the removal up ---------------------------------


async def test_remove_does_not_wait_for_a_transaction_that_writes_the_sources_assets(
    migrated_database_url: str,
) -> None:
    """Mutation: with ``FOR UPDATE`` the removal waits for the insert's foreign-key lock."""
    async with open_connections(migrated_database_url, 2) as (syncing, remover):
        source = await make_source(syncing)
        await remover.execute("SET lock_timeout = '500ms'")
        async with syncing.transaction():
            await add_asset(syncing, source.id)
            assert await remove(remover, source.id) is True
            assert await state(remover, source.id) == GONE
        assert await state(remover, source.id) == GONE
