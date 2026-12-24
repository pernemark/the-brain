"""The purge through the command's own run (M12-6 criteria 1 to 7, 9 to 11, 13 and 18), on real
PostgreSQL, S3 and OpenSearch. Synthetic data only.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from brain.config import Settings
from brain.core import content_purge
from brain.core.catalog.errors import SourceRemoved
from brain.core.catalog.sources import upsert
from brain.core.connector_api import Change
from brain.extraction import extraction_purge
from brain.operations import purge, purge_run
from brain.relationships import store, traversal
from brain.relationships.claims import RevisionRef
from brain.search import index_purge
from brain.testing.fake_connector import revision_of
from tests.core.retired_support import FRESHNESS
from tests.operations.purge_support import (
    CANARY,
    DAY,
    KEPT_COLUMNS,
    WINDOW,
    PurgeWorld,
    columns_holding,
    purge_world,
)
from tests.permissions.support import scope
from tests.relationships.support import claim

pytestmark = pytest.mark.anyio

A_ONE, A_TWO, B_ONE, LOOSE, OTHER = "a-one", "a-two", "b-one", "loose", "other-one"
EVERYBODY = ["alice", "bob", "indexer"]
SECOND = timedelta(seconds=1)


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


async def filled(world: PurgeWorld, *, canary: str | None = None) -> None:
    """Two items in A, one in B, one in no collection, one at the other source; ``canary`` has the
    canary in every text field."""
    for item, collection in ((A_ONE, "A"), (A_TWO, "A"), (B_ONE, "B"), (LOOSE, None)):
        if item == canary:
            world.put_canary(item, collection=collection)
        else:
            world.put(item, f"# Heading\n\nText of {item}.\n", collection=collection)
    world.put(OTHER, "# Heading\n\nText of the other source.\n", other=True)
    await world.settle()


async def cut(world: PurgeWorld, how: str, item: str) -> None:
    """Make ``item`` due in one of the three ways."""
    if how == "deleted":
        world.hold.rig.backend.delete(item)
        await world.hold.rig.sync()
    elif how == "retired":
        await world.hold.retire("A")
    else:
        await world.remove_source()


# --- 1: the policy -------------------------------------------------------------------------------


@pytest.mark.parametrize("dry_run", [False, True])
async def test_without_a_policy_nothing_is_purged(world: PurgeWorld, dry_run: bool) -> None:
    await filled(world, canary=A_ONE)
    await cut(world, "retired", A_ONE)
    await world.expire()
    world.fields["purge_retention_seconds"] = None
    before = await world.everything()
    with pytest.raises(purge.Refused) as refused:
        await world.purge(dry_run=dry_run)
    assert str(refused.value) == "no retention policy"
    assert await world.everything() == before


@pytest.mark.parametrize("value", [0, 86_399, 315_360_001, True, -1])
def test_a_window_out_of_range_is_refused(value: Any) -> None:
    with pytest.raises(ValidationError):
        Settings(purge_retention_seconds=value)
    assert Settings().purge_retention_seconds is None
    assert Settings(purge_retention_seconds=86_400).purge_retention_seconds == 86_400


# --- 2: the window -------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["deleted", "retired", "removed"])
async def test_the_window_is_exact(
    world: PurgeWorld, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's time is fixed by a hook, so that both sides of the bound are one second away."""
    await filled(world)
    await cut(world, how, A_ONE)
    ((now,),) = await world.rows("SELECT now()")
    moment = purge_run.Moment(now, now - WINDOW)

    async def fixed(*_: object) -> purge_run.Moment:
        return moment

    monkeypatch.setattr(purge, "_moment", fixed)
    table, column = {
        "deleted": ("assets", "deleted_at"),
        "retired": ("collections", "retired_at"),
        "removed": ("sources", "removed_at"),
    }[how]
    move = f"UPDATE {table} SET {column} = %s WHERE {column} IS NOT NULL"
    await world.rows(move, now - WINDOW + SECOND)
    before = await world.everything()
    report = await world.clean()
    assert not any(report.totals.values())
    assert await world.everything() == before
    await world.rows(move, now - WINDOW)
    report = await world.clean()
    counts = {"deleted": 1, "retired": 2, "removed": 4}
    assert {kind: report.totals[kind] for kind in counts} == {
        kind: count if kind == how else 0 for kind, count in counts.items()
    }


async def test_a_live_item_is_never_due(world: PurgeWorld) -> None:
    """However old, and whatever the source says of its permissions; in a disabled source too."""
    items = ("denied", "narrower", "empty", "unknown", "error")
    for item in items:
        world.put(item, f"# Heading\n\nText of {item}.\n", "g", "h")
    await filled(world)
    backend, connector = world.hold.rig.backend, world.hold.connector
    backend.set_permissions("narrower", [world.hold.rig.principal("h")])
    backend.set_permissions("empty", [])
    backend.denied.add("denied")
    backend.unknown.add("unknown")
    connector.fail_permissions["error"] = RuntimeError("synthetic")
    await world.hold.rig.reconcile()
    await world.work()
    await world.rows("UPDATE sources SET enabled = false WHERE id = %s", world.source())
    await world.expire()
    await world.rows("UPDATE content_objects SET stored_at = now() - interval '400 days'")
    await world.rows("UPDATE assets SET created_at = now() - interval '400 days'")
    before = await world.everything()
    report = await world.clean()
    assert not any(report.totals.values())
    assert await world.everything() == before


# --- 3 and 4: nothing is left, and the tombstone -------------------------------------------------


@pytest.mark.parametrize("how", ["deleted", "retired", "removed"])
async def test_nothing_of_the_item_is_left(world: PurgeWorld, how: str) -> None:
    await filled(world, canary=A_ONE)
    held = await columns_holding(world.url, CANARY)
    # The controls: the canary is in every field and in every kind of copy.
    assert {
        ("assets", "path"),
        ("assets", "title"),
        ("assets", "canonical_url"),
        ("relationships", "object_key"),
        ("asset_changes", "new_path"),
    } <= held
    assert len([key for key in await world.traces() if key.startswith("sha256/")]) == 2
    assert await world.documents_of(A_ONE)
    assert await columns_holding(world.url, A_ONE) >= KEPT_COLUMNS
    asset = await world.id_of(A_ONE)
    facts = ("asset_revisions", "permission_evidence", "coverage_items")
    of_it = "SELECT count(*) > 0 FROM {} WHERE asset_id = %s"
    assert [await world.rows(of_it.format(name), asset) for name in facts] == [[(True,)]] * 3
    await cut(world, how, A_ONE)
    await world.expire()
    await world.clean()
    assert await world.traces() == []
    assert [await world.rows(of_it.format(name), asset) for name in facts] == [[(False,)]] * 3
    left = await columns_holding(world.url, A_ONE)
    assert left == (set() if how == "removed" else KEPT_COLUMNS)


async def test_a_tombstone_is_done(world: PurgeWorld) -> None:
    await filled(world, canary=A_ONE)
    fixed = "SELECT id, source_id, external_id, created_at, collection_id FROM assets ORDER BY id"
    before = await world.rows(fixed)
    await cut(world, "retired", A_ONE)
    await world.expire()
    await world.clean()
    assert await world.rows(fixed) == before
    ((*shape,),) = await world.rows(
        "SELECT path, title, canonical_url, current_revision_id, current_evidence_id, "
        "deleted_at IS NOT NULL FROM assets WHERE external_id = %s",
        A_ONE,
    )
    assert shape == [A_ONE, None, None, None, None, True]
    after = await world.everything()
    report = await world.clean()
    assert not any(report.totals.values())
    assert await world.everything() == after


async def test_evidence_of_an_ignored_change_goes_alone(world: PurgeWorld) -> None:
    await filled(world)
    await cut(world, "deleted", LOOSE)
    await world.expire()
    await world.clean()
    world.hold.quietly(lambda: world.put(LOOSE, "again", "public"))
    await world.hold.report(Change("changed", LOOSE, "late", "docs/again.md", "r-late"))
    asset = await world.id_of(LOOSE)
    logged = "SELECT * FROM asset_changes WHERE asset_id = %s ORDER BY id"
    evidence = "SELECT count(*) FROM permission_evidence WHERE asset_id = %s"
    log = await world.rows(logged, asset)
    assert len(log) == 2
    assert await world.rows(evidence, asset) == [(1,)]
    assert await world.seen_by(LOOSE) == []
    assert (await world.clean()).totals["deleted"] == 1
    assert await world.rows(evidence, asset) == [(0,)]
    assert await world.rows(logged, asset) == log
    assert await world.seen_by(LOOSE) == []
    after = await world.everything()
    assert not any((await world.clean()).totals.values())
    assert await world.everything() == after


# --- 5 to 7: retired, reinstated, returned -------------------------------------------------------


@pytest.mark.parametrize("way", ["sync", "reconcile"])
async def test_the_hold_of_a_retired_collection_survives(world: PurgeWorld, way: str) -> None:
    await filled(world)
    await cut(world, "retired", A_ONE)
    await world.expire()
    retired = await world.hold.retired_at("A")
    stored = await world.hold.stored_in(A_ONE)
    await world.clean()
    if way == "sync":
        world.hold.rig.backend.delete(A_ONE)
        world.put(A_ONE, "moved", "public", collection="B")
        await world.hold.rig.sync()
    else:
        world.hold.relist(A_ONE, "B")
        await world.hold.rig.reconcile()
    await world.work()
    assert await world.hold.stored_in(A_ONE) == stored
    assert await world.hold.retired_at("A") == retired
    assert await world.seen_by(A_ONE) == []
    await world.clean()
    assert await world.hold.stored_in(A_ONE) == stored
    assert await world.hold.retired_at("A") == retired
    assert await world.seen_by(A_ONE) == []


async def reread(world: PurgeWorld) -> None:
    """After a reinstate: nothing shows until a reconcile brings back what the source lists."""
    await world.hold.reinstate("A")
    for item in (A_ONE, A_TWO):
        if await world.hold.deleted(item):
            assert await world.seen_by(item) == []
    world.hold.rig.backend.set_permissions(A_TWO, [world.hold.rig.principal("h")])
    await world.hold.rig.reconcile()
    await world.work()
    assert await world.seen_by(A_ONE) == EVERYBODY
    assert await world.seen_by(A_TWO) == ["bob", "indexer"]
    assert await world.documents_of(A_ONE)


async def test_a_reinstate_after_a_purge_shows_nothing(world: PurgeWorld) -> None:
    await filled(world)
    await cut(world, "retired", A_ONE)
    await world.expire()
    assert (await world.clean()).totals["retired"] == 2
    await reread(world)


async def test_a_reinstate_half_way_through_the_collection(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    await filled(world)
    await cut(world, "retired", A_ONE)
    await world.expire()
    monkeypatch.setattr(purge_run, "PURGE_BATCH", 1)
    remove, calls = index_purge.remove, 0

    async def stops(*given: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic stop")
        await remove(*given)

    monkeypatch.setattr(index_purge, "remove", stops)
    report = await world.purge()
    assert [(p.step, p.error, p.busy) for p in report.problems] == [
        ("items", "RuntimeError", False)
    ]
    assert report.totals["retired"] == 1
    await reread(world)


async def test_a_reinstate_within_the_window_loses_nothing(world: PurgeWorld) -> None:
    await filled(world)
    before = await world.everything()
    await cut(world, "retired", A_ONE)
    await world.expire(by=WINDOW - DAY)
    assert not any((await world.clean()).totals.values())
    await world.hold.reinstate("A")
    after = await world.everything()
    stamps = {"collections", "content_objects"}
    for name in before["tables"].keys() - stamps:
        assert after["tables"][name] == before["tables"][name], name
    assert (after["objects"], after["documents"]) == (before["objects"], before["documents"])
    assert await world.seen_by(A_ONE) == EVERYBODY


@pytest.mark.parametrize("way", ["sync", "reconcile"])
async def test_a_deleted_item_returns(world: PurgeWorld, way: str) -> None:
    """Under the change key of its first event through a sync, and unannounced."""
    await filled(world)
    ((key,),) = await world.rows(
        "SELECT change_key FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.external_id = %s AND c.kind = 'added'",
        LOOSE,
    )
    await cut(world, "deleted", LOOSE)
    await world.expire()
    assert (await world.clean()).totals["deleted"] == 1
    world.hold.quietly(lambda: world.put(LOOSE, "# Back\n\nAgain here.\n", "h"))
    if way == "sync":
        item = world.hold.rig.backend.items[LOOSE]
        await world.hold.report(Change("added", LOOSE, key, item.path, revision_of(item.content)))
    else:
        await world.hold.rig.reconcile()
    await world.work()
    assert await world.seen_by(LOOSE) == ["bob", "indexer"]
    assert await world.documents_of(LOOSE)


# --- 9: a removed source -------------------------------------------------------------------------


async def test_a_removed_source_leaves_its_name(world: PurgeWorld) -> None:
    await filled(world, canary=A_ONE)
    kept = {
        name: [row for row in rows if str(world.source(other=True)) in row]
        for name, rows in (await world.everything())["tables"].items()
    }
    documents = await world.documents()
    await world.remove_source()
    await world.expire()
    report = await world.clean()
    assert (report.totals["removed"], report.totals["collections"]) == (4, 2)
    for table in ("assets", "collections", "coverage_items", "search_index_entries"):
        query = f"SELECT count(*) FROM {table} WHERE source_id = %s"
        assert await world.rows(query, world.source()) == [(0,)]
    assert len(await world.rows("SELECT 1 FROM sync_runs")) == 2
    tables = (await world.everything())["tables"]
    for name, rows in kept.items():
        assert [row for row in tables[name] if str(world.source(other=True)) in row] == rows, name
    other = str(await world.id_of(OTHER))
    for index, held in (await world.documents()).items():
        assert held == {k: d for k, d in documents[index].items() if d["asset_id"] == other}
        assert held
    async with world.env.connect() as conn:
        with pytest.raises(SourceRemoved):
            await upsert(conn, name="hold-src", connector_type=world.hold.rig.connector_type)
    assert not any((await world.clean()).totals.values())


# --- 10, 11 and 13: blobs ------------------------------------------------------------------------


async def test_shared_bytes_go_with_the_last_item(world: PurgeWorld) -> None:
    shared = f"# Shared\n\nBody {CANARY}.\n"
    world.put("one", shared)
    world.put("two", shared, other=True)
    await filled(world)
    held = world.objects()
    marked = {key for key, data in held.items() if CANARY.encode() in data}
    assert len(marked) == 2  # one source blob and one result for both
    documents = {k: d for i in (await world.documents()).values() for k, d in i.items()}
    two = str(await world.id_of("two"))
    world.hold.rig.backend.delete("one")
    await world.hold.rig.sync()
    await world.expire()
    report = await world.clean()
    assert (report.totals["records"], report.totals["blobs"]) == (0, 0)
    assert world.objects() == held
    left = {k: d for i in (await world.documents()).values() for k, d in i.items()}
    assert left == {
        k: d for k, d in documents.items() if d["asset_id"] != str(await world.id_of("one"))
    }
    assert any(d["asset_id"] == two for d in left.values())
    world.hold.other.backend.delete("two")
    await world.hold.other.sync()
    await world.expire()
    report = await world.clean()
    assert (report.totals["records"], report.totals["blobs"]) == (1, 2)
    assert world.objects() == {k: d for k, d in held.items() if k not in marked}


async def test_a_result_shared_by_two_records_goes_with_the_last(world: PurgeWorld) -> None:
    """Two source blobs whose records name the same result."""
    world.put("one", "first bytes")
    world.put("two", "second bytes")
    await filled(world)
    ((result,),) = await world.rows(
        "UPDATE extractions SET result_hash = (SELECT max(result_hash) FROM extractions e "
        "JOIN asset_revisions r ON r.content_hash = e.content_hash JOIN assets a "
        "ON a.id = r.asset_id WHERE a.external_id = 'two') WHERE content_hash = (SELECT "
        "r.content_hash FROM asset_revisions r JOIN assets a ON a.id = r.asset_id "
        "WHERE a.external_id = 'one') RETURNING result_hash"
    )
    await cut(world, "deleted", "one")
    await world.expire()
    assert (await world.clean()).totals["records"] == 1
    assert [key for key in world.objects() if result in key]
    await cut(world, "deleted", "two")
    await world.expire()
    assert (await world.clean()).totals["records"] == 1
    assert not [key for key in world.objects() if result in key]


STEPS = ["purge_replaced", "source_documents", "remove", "purge_records", "purge_blobs", "after"]


@pytest.mark.parametrize("step", STEPS)
async def test_an_extract_job_between_two_steps(
    world: PurgeWorld, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M07-10's repair makes no purged text again; what a job stores during the run goes with the
    first run after the grace."""
    await filled(world, canary=A_ONE)
    current = await world.rows("SELECT extraction_id FROM revision_extractions ORDER BY 1")
    # The pipeline has work to do on the canary: its result is not recorded yet.
    await world.rows(
        "DELETE FROM revision_extractions x USING assets a "
        "WHERE a.id = x.asset_id AND a.external_id = %s",
        A_ONE,
    )
    await cut(world, "deleted", A_ONE)
    await world.expire()
    ran = 0

    async def extracted() -> None:
        nonlocal ran
        ran += 1
        await world.work("extract")

    if step != "after":
        owner = {
            "purge_records": extraction_purge,
            "purge_blobs": content_purge,
        }.get(step, index_purge)
        real = getattr(owner, step)
        if step == "source_documents":

            @contextlib.asynccontextmanager
            async def between(*given: Any) -> AsyncIterator[Any]:
                await extracted()
                async with real(*given) as writer:
                    yield writer

            monkeypatch.setattr(owner, step, between)
        else:

            async def before(*given: Any) -> Any:
                await extracted()
                return await real(*given)

            monkeypatch.setattr(owner, step, before)
    await world.clean()
    if step == "after":
        await extracted()
    assert ran
    monkeypatch.undo()
    await world.expire()
    await world.clean()
    assert await world.traces() == []
    # The results of live items are all there.
    kept = await world.rows("SELECT extraction_id FROM revision_extractions ORDER BY 1")
    assert {row[0] for row in kept} < {row[0] for row in current}
    results = await world.rows("SELECT result_hash FROM extractions WHERE result_hash IS NOT NULL")
    keys = " ".join(world.objects())
    assert results
    assert all(row[0] in keys for row in results)


async def test_a_lost_result_of_a_live_item_is_repaired_after_a_run(world: PurgeWorld) -> None:
    await filled(world, canary=A_ONE)
    await cut(world, "deleted", A_ONE)
    await world.expire()
    await world.clean()
    ((result,),) = await world.rows(
        "SELECT e.result_hash FROM extractions e JOIN revision_extractions x "
        "ON x.extraction_id = e.id JOIN assets a ON a.id = x.asset_id WHERE a.external_id = %s",
        B_ONE,
    )
    (key,) = [key for key in world.objects() if result in key]
    world.client.delete_object(Bucket=world.bucket, Key=key)
    await world.rows("DELETE FROM content_objects WHERE content_hash = %s", result)
    await world.work("extract")
    assert key in world.objects()
    assert not any((await world.clean()).totals.values())
    assert key in world.objects()


async def test_leftovers_are_collected_after_the_grace(world: PurgeWorld) -> None:
    """The blob of a rolled-back batch, a result without a record, a row without its object."""
    await filled(world)
    store = world.env.store
    kept = world.objects()
    for data in (b"of a rolled-back batch", b"a result without a record", b"already gone"):
        ref = await store.put(data, "text/plain")
    (gone,) = [key for key in world.objects() if ref.content_hash in key]
    world.client.delete_object(Bucket=world.bucket, Key=gone)
    assert (await world.clean()).totals["blobs"] == 0
    await world.rows(
        "UPDATE content_objects SET stored_at = now() - %s", content_purge.BLOB_GRACE + SECOND
    )
    assert (await world.clean()).totals["blobs"] == 3
    assert world.objects() == kept
    assert len(await world.rows("SELECT 1 FROM content_objects")) == len(kept)


# --- 18: relationships ---------------------------------------------------------------------------


async def test_relationships_go_with_their_last_evidence(world: PurgeWorld) -> None:
    await filled(world)
    gone, two, bee, loose = [await world.id_of(i) for i in (A_ONE, A_TWO, B_ONE, LOOSE)]
    claims = {
        gone: [claim(loose, "url:one.test/a"), claim(loose, "url:both.test/a")],
        bee: [claim(loose, "url:both.test/a"), claim(gone, "url:subject.test/a")],
        loose: [claim(loose, "url:object.test/a", obj=gone), claim(two, "url:two.test/a")],
    }
    async with world.env.connect() as conn:
        for asset, made in claims.items():
            cursor = await conn.execute(
                "SELECT current_revision_id FROM assets WHERE id = %s", (asset,)
            )
            row = await cursor.fetchone()
            assert row is not None
            found = await store.record(conn, RevisionRef(asset, row[0]), frozenset({"link"}), made)
            assert found.status == "written"
    await cut(world, "deleted", A_ONE)
    await world.expire()
    before = await world.rows("SELECT count(*) FROM relationships")
    removed = (await world.clean()).totals["relationships"]
    assert await world.rows("SELECT count(*) + %s FROM relationships", removed) == before
    links = "SELECT object_key FROM relationships WHERE predicate = 'links_to'"  # not inferred
    keys = {r[0] for r in await world.rows(links)}
    assert keys == {"url:both.test/a", "url:object.test/a", "url:two.test/a"}
    async with world.env.connect() as conn:
        subject = world.hold.subjects[0]
        related = await traversal.related(
            conn,
            subject,
            scope(world.source(), principals=subject),
            loose,
            predicates=None,
            depth=1,
            limit=10,
            freshness=FRESHNESS,
        )
    links_to = [edge for edge in related.edges if edge.predicate == "links_to"]
    shown = {edge.object_key: edge.object_asset_id for edge in links_to}
    assert shown == {"url:both.test/a": None, "url:object.test/a": None}
