"""The purge beside every other writer (M12-6 criterion 14), and the extract job that finds a
record the purge is deleting. Real PostgreSQL, S3 and OpenSearch; synthetic data only.

The other writer starts right before a lock of decision 4 is asked for, or right before the commit.
It is given a moment to commit; what it cannot do beside the locks it does after them.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.core.catalog import purge as catalog
from brain.core.catalog import source_removal
from brain.core.db import connection_kwargs
from brain.operations import purge
from brain.search import index_locks
from tests.operations.purge_support import CANARY, PurgeWorld, purge_world
from tests.operations.test_purge import A_ONE, A_TWO, B_ONE, LOOSE, OTHER, cut, filled

pytestmark = pytest.mark.anyio

MOMENT = 0.5
# Before which statement of the purge the other writer starts.
POINTS = {
    "index lock": "pg_try_advisory_lock_shared",
    "source lock": "SELECT pg_advisory_lock(",
    "checkpoint": "INSERT INTO sync_checkpoints",
    "collections": "SELECT id FROM collections WHERE id IN",
    "items": "SELECT id FROM assets WHERE id = ANY",
    "relationships": "SELECT r.id FROM relationships r WHERE r.subject_asset_id",
    "commit": "INSERT INTO asset_changes",
}


class Hooked(psycopg.AsyncConnection[Any]):
    """Calls each of ``hooks`` once: a fragment of a statement, with what to await before it, or
    after it if the key starts with ``after``."""

    hooks: dict[str, Callable[[], Awaitable[None]]]

    async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        for fragment in [f for f in self.hooks if f in text]:
            await self.hooks.pop(fragment)()
        cursor = await super().execute(query, *args, **kwargs)
        for key in [k for k in self.hooks if k.startswith("after ") and k[6:] in text]:
            await self.hooks.pop(key)()
        return cursor


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch) -> dict[str, Callable[[], Awaitable[None]]]:
    """The hooks of the next run, over every connection it makes."""
    waiting: dict[str, Callable[[], Awaitable[None]]] = {}

    def connections(settings: Any) -> Any:
        @contextlib.asynccontextmanager
        async def connect() -> AsyncIterator[Hooked]:
            made = await Hooked.connect(**connection_kwargs(settings))
            made.hooks = waiting
            async with made as conn:
                yield conn

        return connect

    monkeypatch.setattr(purge, "connections", connections)
    return waiting


async def _restore(world: PurgeWorld) -> None:
    world.put(LOOSE, "# Back\n\nAgain here.\n", "g")
    await world.hold.rig.sync()


async def _reconcile(world: PurgeWorld) -> None:
    world.hold.quietly(lambda: world.put(LOOSE, "# Back\n\nAgain here.\n", "g"))
    await world.hold.rig.reconcile()


async def _remove(world: PurgeWorld) -> None:
    async with await world.hold.connect() as conn:
        await source_removal.remove(conn, world.source())


WRITERS: dict[str, Callable[[PurgeWorld], Awaitable[None]]] = {
    "restore": _restore,
    "reconcile": _reconcile,
    "retire": lambda world: _done(world.hold.retire("B")),
    "reinstate": lambda world: world.hold.reinstate("A"),
    "remove": _remove,
    "index": lambda world: world.work("index"),
    "extract": lambda world: world.work("extract"),
    "link": lambda world: world.work("link_relationships"),
    "code_index": lambda world: world.work("code_index"),
}


async def _done(made: Awaitable[object]) -> None:
    await made


async def baseline(world: PurgeWorld) -> None:
    """Every item is live and indexed again, then ``LOOSE`` is deleted and A retired, both past
    the window."""
    await world.rows("UPDATE sources SET enabled = true, removed_at = NULL")
    await world.rows("UPDATE collections SET retired_at = NULL")
    world.hold.quietly(lambda: _present(world, LOOSE))
    await world.hold.rig.reconcile()
    await world.work("extract", "link_relationships", "index")
    for item in (A_ONE, A_TWO, B_ONE, LOOSE):
        assert not await world.hold.deleted(item), item
        assert await world.documents_of(item), item
    await cut(world, "deleted", LOOSE)
    await cut(world, "retired", A_ONE)
    await world.expire()


def _present(world: PurgeWorld, item: str) -> None:
    if world.hold.rig.backend.items[item].deleted:
        world.put(item, "# Heading\n\nText once more.\n")


async def whole(world: PurgeWorld, item: str) -> None:
    """The item has all its catalog rows, and its documents after the next index job."""
    asset = await world.id_of(item)
    ((path, title, revision, evidence, deleted),) = await world.rows(
        "SELECT path, title, current_revision_id, current_evidence_id, deleted_at FROM assets "
        "WHERE id = %s",
        asset,
    )
    assert None not in (title, revision, evidence), item
    assert (path.endswith(".md"), deleted) == (True, None), item
    for table in ("asset_revisions", "permission_evidence", "coverage_items"):
        assert await world.rows(f"SELECT 1 FROM {table} WHERE asset_id = %s", asset), (item, table)
    await world.work("extract", "index")
    assert await world.documents_of(item), item


@pytest.mark.parametrize("writer", WRITERS)
async def test_beside_every_other_writer(
    world: PurgeWorld, hooks: dict[str, Callable[[], Awaitable[None]]], writer: str
) -> None:
    await filled(world)
    for point, fragment in POINTS.items():
        await baseline(world)
        started: list[asyncio.Task[None]] = []

        async def start(into: list[asyncio.Task[None]] = started) -> None:
            into.append(asyncio.ensure_future(_done(WRITERS[writer](world))))
            await asyncio.wait(into, timeout=MOMENT)

        hooks.clear()
        hooks[fragment] = start
        report = await world.purge()
        assert started, point
        assert [p.fields() for p in report.problems if not p.busy] == [], point
        await asyncio.wait(started, timeout=60)
        if started[0].exception() is not None:  # a job may lose its race once
            assert writer in ("index", "extract", "link"), point
            await WRITERS[writer](world)
        assert (await world.clean()).problems == []
        if writer == "reconcile":  # it leaves an item that changed since its listing to the next
            await world.hold.rig.reconcile()
        if writer in ("restore", "reconcile"):
            await whole(world, LOOSE)
            assert await world.seen_by(LOOSE) == ["alice", "bob", "indexer"]
        else:
            assert await world.seen_by(LOOSE) == [], point
        for item in (A_ONE, A_TWO):  # purged, or saved whole by the reinstate
            if await world.hold.deleted(item):
                assert await world.seen_by(item) == [], point
                assert not await world.documents_of(item), point
            else:
                assert writer == "reinstate", point
                await whole(world, item)
        if writer not in ("remove", "retire"):
            await whole(world, B_ONE)


async def test_an_item_that_is_not_due_under_the_locks_is_kept(
    world: PurgeWorld, hooks: dict[str, Callable[[], Awaitable[None]]]
) -> None:
    """Both saved between the removal of the documents and the first lock of the catalog."""
    await filled(world)
    await baseline(world)

    async def saved() -> None:
        await _restore(world)
        await world.hold.reinstate("A")

    hooks["INSERT INTO sync_checkpoints"] = saved  # the first statement on that row
    report = await world.clean()
    assert not any(report.totals[kind] for kind in catalog.CLASSES)
    for item in (A_ONE, A_TWO, LOOSE):
        assert not await world.documents_of(item)
    for item in (A_ONE, A_TWO, LOOSE):
        await whole(world, item)


@pytest.mark.parametrize(
    "fragment",
    ["UPDATE assets SET deleted_at = coalesce", POINTS["commit"]],
    ids=["before-the-first-write", "before-the-commit"],
)
async def test_a_reinstate_waits_for_the_batchs_commit(
    world: PurgeWorld, hooks: dict[str, Callable[[], Awaitable[None]]], fragment: str
) -> None:
    """It waits for the collection's row, and the items it was too late for are tombstones, which
    the next reconcile brings back. Only the start before the first write shows the lock of
    ``hold``: the later writes of the batch lock the row too, through the foreign key."""
    await filled(world)
    await world.hold.retire("A")
    await world.expire()
    started: list[asyncio.Task[None]] = []

    async def start() -> None:
        started.append(asyncio.ensure_future(world.hold.reinstate("A")))
        await world.hold.wait_for_blocked("FROM collections WHERE id")  # ``pg_locks``
        assert not started[0].done()

    hooks[fragment] = start
    report = await world.clean()
    await started[0]
    assert report.totals["retired"] == 2
    assert await world.hold.retired_at("A") is None
    for item in (A_ONE, A_TWO):
        assert await world.hold.deleted(item), item
    await world.hold.rig.sync()  # the checkpoint stayed where it was
    for item in (A_ONE, A_TWO):
        assert await world.hold.deleted(item), item
    await world.hold.rig.reconcile()
    for item in (A_ONE, A_TWO):
        await whole(world, item)
        assert await world.seen_by(item) == ["alice", "bob", "indexer"], item


async def test_a_rebuild_makes_a_source_busy_and_the_next_one_is_done(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    await filled(world, canary=A_ONE)
    await cut(world, "retired", A_ONE)
    world.hold.other.backend.delete(OTHER)
    await world.hold.other.sync()
    await world.expire()
    # The sources are taken in id order; the first is busy.
    first, second = sorted((world.source(), world.source(other=True)))
    kept = await world.rows("SELECT a::text FROM assets a WHERE source_id = %s ORDER BY 1", first)
    real = catalog.due_page
    async with await world.hold.connect() as rebuild:
        held = contextlib.AsyncExitStack()
        await held.enter_async_context(index_locks.index_lock(rebuild, 5))

        async def page(given: Any, source: Any, *rest: Any) -> Any:
            if source == second:
                await held.aclose()  # the rebuild ends here
            return await real(given, source, *rest)

        monkeypatch.setattr(catalog, "due_page", page)
        report = await world.purge()
    assert [(p.source_id, p.step, p.error, p.busy) for p in report.problems] == [
        (first, "items", "IndexBusy", True)
    ]
    left = "SELECT a::text FROM assets a WHERE source_id = %s ORDER BY 1"
    assert await world.rows(left, first) == kept
    due = "SELECT count(*) FROM asset_changes WHERE change_key LIKE 'purge:%%'"
    assert (await world.rows(due))[0][0] == (1 if second == world.source(other=True) else 2)


async def test_an_extract_job_loses_a_record_once(
    world: PurgeWorld, hooks: dict[str, Callable[[], Awaitable[None]]]
) -> None:
    """A revision is committed between the DELETE of the extraction records and its commit. The
    extract job finds the record, which is still visible, and its link breaks the foreign key once;
    the retry makes the record again."""
    text = f"# Same\n\nBody {CANARY}.\n"
    world.put("one", text)
    await filled(world)
    await cut(world, "deleted", "one")
    await world.expire()
    running: list[asyncio.Task[None]] = []

    async def between() -> None:
        world.put("again", text)
        await world.hold.rig.sync()
        running.append(asyncio.ensure_future(world.work("extract")))
        await world.hold.wait_for_blocked("INSERT INTO revision_extractions")

    hooks["after DELETE FROM extractions"] = between
    report = await world.clean()
    assert report.totals["records"] == 1
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await running[0]
    await world.work("extract", "index")
    assert await world.rows(
        "SELECT x.outcome FROM revision_extractions x JOIN assets a ON a.id = x.asset_id "
        "WHERE a.external_id = 'again'"
    ) == [("extracted",)]
    assert await world.documents_of("again")
    assert await world.seen_by("again") == ["alice", "bob", "indexer"]
