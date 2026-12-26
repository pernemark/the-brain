"""The catalog part of the purge (M12-6 decisions 3 to 5), through the real sync and reconcile:
what is due, the tombstone, and the rows of a removed source. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import pytest

from brain.core.catalog import purge
from brain.core.connector_api import Change
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.retired_support import A1, A2_PUBLIC, B1, B2, LOOSE, HoldRig, hold_rig

pytestmark = pytest.mark.anyio

WINDOW = timedelta(days=30)
SECOND = timedelta(seconds=1)


@pytest.fixture
async def world() -> AsyncIterator[HoldRig]:
    with temporary_database(services.database_url()) as url:
        async with hold_rig(url) as made:
            yield made


async def cutoff(world: HoldRig) -> datetime:
    found = await world.rig.one("SELECT now()")
    assert isinstance(found, datetime)
    return found - WINDOW


async def due(world: HoldRig, at: datetime) -> dict[str, tuple[str, bool]]:
    """Every due item of the source by external id: its class, and whether it is a tombstone."""
    async with await world.connect() as conn:
        ids = await purge.due_page(conn, world.rig.source_id, at, None, 100)
        found = {item.id: (item.kind, item.bare) for item in await purge.still_due(conn, ids, at)}
    rows = await world.rig.rows(
        "SELECT id, external_id FROM assets WHERE id = ANY(%s)", list(found)
    )
    return {name: found[asset] for asset, name in rows}


async def run(world: HoldRig, at: datetime) -> int:
    """One batch over the source, without relationships."""
    async with await world.connect() as conn:
        ((source,),) = [
            (s,) for s in await purge.list_sources(conn, at) if s.id == world.rig.source_id
        ]
        ids = await purge.due_page(conn, source.id, at, None, 100)
        async with conn.transaction():
            await purge.hold(conn, source, ids, at)
            found = await purge.still_due(conn, ids, at)
            await purge.purge_items(conn, found)
        if source.removed:
            await purge.purge_collections(conn, source.id, at, at)
    return len(found)


async def moved(world: HoldRig, table: str, column: str, where: str, to: datetime) -> None:
    await world.rig.rows(
        f"UPDATE {table} SET {column} = %s WHERE {where} RETURNING 1",
        to,
    )


async def row(world: HoldRig, item: str) -> dict[str, Any]:
    ((found,),) = await world.rig.rows(
        "SELECT to_jsonb(a) FROM assets a WHERE source_id = %s AND external_id = %s",
        world.rig.source_id,
        item,
    )
    assert isinstance(found, dict)
    return found


async def test_the_bound_of_the_window_is_due_and_a_second_inside_is_not(world: HoldRig) -> None:
    at = await cutoff(world)
    world.rig.backend.delete(LOOSE)
    world.rig.backend.delete(B1)
    await world.rig.sync()
    await world.retire("A")
    assert await due(world, at) == {}
    await moved(world, "assets", "deleted_at", f"external_id = '{LOOSE}'", at)
    await moved(world, "assets", "deleted_at", f"external_id = '{B1}'", at + SECOND)
    await moved(world, "collections", "retired_at", "retired_at IS NOT NULL", at + SECOND)
    assert await due(world, at) == {LOOSE: ("deleted", False)}
    await moved(world, "collections", "retired_at", "retired_at IS NOT NULL", at)
    retired = ("retired", False)
    assert await due(world, at) == {LOOSE: ("deleted", False), A1: retired, A2_PUBLIC: retired}


async def test_the_first_class_counts(world: HoldRig) -> None:
    at = await cutoff(world)
    world.rig.backend.delete(A1)
    await world.rig.sync()
    await world.retire("A")
    await moved(world, "assets", "deleted_at", "deleted_at IS NOT NULL", at)
    assert await due(world, at) == {A1: ("deleted", False)}
    await moved(world, "collections", "retired_at", "retired_at IS NOT NULL", at)
    assert (await due(world, at))[A1] == ("retired", False)
    await moved(world, "sources", "removed_at", "name = 'hold-src' AND NOT enabled", at)
    assert (await due(world, at))[A1] == ("retired", False)  # enabled: nothing was removed
    await world.rig.rows(
        "UPDATE sources SET enabled = false, removed_at = %s WHERE name = 'hold-src' RETURNING 1",
        at,
    )
    assert {kind for kind, _ in (await due(world, at)).values()} == {"removed"}
    assert set(await due(world, at)) == {A1, A2_PUBLIC, B1, B2, LOOSE}


async def test_a_tombstone_has_the_engines_shape_and_is_done(world: HoldRig) -> None:
    at = await cutoff(world)
    await world.retire("A")
    await moved(world, "collections", "retired_at", "retired_at IS NOT NULL", at)
    before = await row(world, A1)
    others = await world.contents([B1, B2, LOOSE])
    assert await run(world, at) == 2
    after = await row(world, A1)
    assert after["deleted_at"] is not None
    assert after == {
        **before,
        "deleted_at": after["deleted_at"],
        "path": A1,
        "title": None,
        "canonical_url": None,
        "current_revision_id": None,
        "current_evidence_id": None,
    }
    held = await world.contents([A1])
    assert (held["asset_revisions"], held["permission_evidence"], held["coverage_items"]) == (
        [],
        [],
        [],
    )
    ((kind, key),) = await world.rig.rows(
        "SELECT kind, change_key FROM asset_changes WHERE asset_id = %s", before["id"]
    )
    assert (kind, key[:6]) == ("deleted", "purge:")
    assert await world.contents([B1, B2, LOOSE]) == others
    assert await due(world, at) == {}
    assert await run(world, at) == 0
    assert await world.contents([A1]) == held


async def test_evidence_on_a_tombstone_goes_and_its_log_stays(world: HoldRig) -> None:
    at = await cutoff(world)
    world.rig.backend.delete(LOOSE)
    await world.rig.sync()
    await moved(world, "assets", "deleted_at", "deleted_at IS NOT NULL", at)
    assert await run(world, at) == 1
    world.quietly(lambda: world.add(LOOSE, None, "public"))
    await world.report(Change("changed", LOOSE, "late", "docs/again.txt", "r-late"))
    late = await world.contents([LOOSE])
    assert len(late["asset_changes"]) == 2
    assert late["permission_evidence"]
    assert await world.seen_by(LOOSE) == []
    assert await due(world, at) == {LOOSE: ("deleted", True)}
    assert await run(world, at) == 1
    now = await world.contents([LOOSE])
    assert now["asset_changes"] == late["asset_changes"]
    assert now["permission_evidence"] == []
    assert (await row(world, LOOSE))["current_evidence_id"] is None
    assert await due(world, at) == {}


async def test_a_removed_source_keeps_only_its_row_and_its_runs(world: HoldRig) -> None:
    at = await cutoff(world)
    kept = await world.other.rows("SELECT to_jsonb(a) FROM assets a ORDER BY id")
    await world.rig.rows(
        "UPDATE sources SET enabled = false, removed_at = %s WHERE name = 'hold-src' RETURNING 1",
        at,
    )
    assert await run(world, at) == 5
    source = world.rig.source_id
    for table in ("assets", "collections"):
        assert (
            await world.rig.one(f"SELECT count(*) FROM {table} WHERE source_id = %s", source) == 0
        )
    for table in ("sync_runs", "sync_checkpoints"):
        assert await world.rig.one(f"SELECT count(*) FROM {table} WHERE source_id = %s", source)
    left = await world.other.rows(
        "SELECT to_jsonb(a) FROM assets a WHERE source_id = %s ORDER BY id", world.other.source_id
    )
    assert left == [r for r in kept if r[0]["source_id"] == str(world.other.source_id)]
    assert left


@pytest.mark.parametrize("way", ["deleted", "retired", "removed"])
async def test_no_evidence_row_and_no_name_of_a_text_is_left(world: HoldRig, way: str) -> None:
    """M10-17 criterion 5: the revisions go before the evidence that names them, and at the end of
    the transaction, where the foreign key is asked, neither is left. The other item keeps both."""
    named = (
        "SELECT count(*), count(e.revision_id), count(DISTINCT e.revision_id) "
        "FROM permission_evidence e JOIN assets a ON a.id = e.asset_id WHERE a.external_id = %s"
    )
    at = await cutoff(world)
    for item in (A1, B1):
        world.edit(item)
    await world.rig.sync()
    await world.rig.reconcile()
    for item in (A1, B1):
        assert await world.rig.one(named, item) == (3, 3, 2)
    if way == "deleted":
        world.rig.backend.delete(A1)
        await world.rig.sync()
        await moved(world, "assets", "deleted_at", "deleted_at IS NOT NULL", at)
    elif way == "retired":
        await world.retire("A")
        await moved(world, "collections", "retired_at", "retired_at IS NOT NULL", at)
    else:
        await world.rig.rows(
            "UPDATE sources SET enabled = false, removed_at = %s WHERE name = 'hold-src' "
            "RETURNING 1",
            at,
        )
    assert await run(world, at) > 0
    assert await world.rig.one(named, A1) == (0, 0, 0)
    assert await world.rig.one(named, B1) == ((0, 0, 0) if way == "removed" else (3, 3, 2))
    assert (
        await world.rig.one(
            "SELECT count(*) FROM permission_evidence e LEFT JOIN asset_revisions r "
            "ON r.id = e.revision_id WHERE e.revision_id IS NOT NULL AND r.id IS NULL"
        )
        == 0
    )
