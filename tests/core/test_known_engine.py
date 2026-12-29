"""The view in the sync and reconcile handlers, on real PostgreSQL (M04-15 criteria 4 to 7).

Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest

from brain.core import known_binding
from brain.core.catalog import known
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    ItemRef,
    KnownItems,
    KnownItemsUnavailable,
    PermissionUnknown,
    Source,
)
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source
from tests.core.engine_support import HookedConnector, Rig, make_rig
from tests.core.known_support import Counting, Known, KnownCallless, live_ids, view_of

pytestmark = pytest.mark.anyio


class Sweeping(HookedConnector):
    def __init__(self, backend: FakeBackend, **kwargs: Any) -> None:
        super().__init__(backend, use_known=True, **kwargs)


def known_rig(url: str, **kwargs: Any) -> Any:
    return make_rig(url, connector_cls=Known, **kwargs)


def connector_of(rig: Rig) -> Known:
    assert isinstance(rig.connector, Known)
    return rig.connector


async def test_each_batch_sees_what_the_earlier_batches_committed(engine_url: str) -> None:
    async with known_rig(engine_url, page_size=2, sync_batch_size=2) as rig:
        for n in range(5):
            rig.add(f"i{n}", f"c{n}".encode())
        await rig.sync()
        assert connector_of(rig).seen_by_changes == [[], ["i0", "i1"], ["i0", "i1", "i2", "i3"]]


async def test_a_removed_item_is_deleted_by_the_sweep_and_restored_when_re_added(
    engine_url: str,
) -> None:
    async with known_rig(engine_url) as rig:
        rig.add("a", b"one", "g")
        rig.add("b", b"two", "g")
        await rig.sync()
        rig.backend.remove("a")
        await rig.sync()
        assert (await rig.runs())[-1][2] == {"deleted": 1}
        assert (await rig.asset("a"))[2] is True
        assert (await rig.asset("b"))[2] is False
        assert [k for k, _ in await rig.changes("a")] == ["added", "deleted"]
        rig.add("a", b"back", "g")
        await rig.sync()
        assert (await rig.asset("a"))[2] is False
        assert [k for k, _ in await rig.changes("a")] == ["added", "deleted", "restored"]
        assert await rig.sees("a")


async def test_permissions_by_id_give_the_items_evidence(engine_url: str) -> None:
    async with known_rig(engine_url) as rig:
        rig.add("a", b"one", "g")
        await rig.sync()
        got: list[Any] = []

        async def by_id(checkpoint: Any) -> None:
            connector = connector_of(rig)
            evidence = await connector.permissions(connector.views[-1], ItemRef("a"))
            got.append(evidence.principal_strings())
            with pytest.raises(PermissionUnknown):
                await connector.permissions(connector.views[-1], ItemRef("absent"))

        rig.connector.hooks["changes"] = by_id
        # `views[-1]` is the source of this very call: the hook runs inside it.
        await rig.sync()
        assert got == [[rig.principal("g")]]


async def test_permissions_during_a_batch_see_the_rename_of_an_earlier_item(
    engine_url: str,
) -> None:
    async with make_rig(engine_url, connector_cls=KnownCallless) as rig:
        rig.add("a", b"one", "g")
        rig.add("b", b"two", "g")
        await rig.sync()
        rig.backend.rename("a", "docs/renamed.txt")
        rig.backend.change("b", b"two again")
        seen: dict[str, str] = {}

        async def look(source: Source, ext: str) -> None:
            seen[ext] = (await source.known.lookup(["a"]))["a"].path

        connector_of(rig).in_permissions = look
        await rig.sync()
        # a's own read comes before its savepoint; b's comes after a's change was written
        assert seen == {"a": "docs/a.txt", "b": "docs/renamed.txt"}


async def test_the_view_takes_no_third_connection_in_a_sync(engine_url: str) -> None:
    async with known_rig(engine_url, page_size=2) as rig:
        for n in range(3):
            rig.add(f"i{n}", f"c{n}".encode())
        await rig.sync()
        rig.backend.remove("i0")
        rig.backend.change("i1", b"new")

        async def look(source: Source, ext: str) -> None:
            await source.known.lookup([ext])

        connector_of(rig).in_permissions = look
        counting = Counting(rig.env.connect)
        counting.install(rig)
        await rig.sync()
        assert (await rig.asset("i0"))[2] is True
        assert counting.most == 2


async def test_a_view_read_after_the_call_raises(engine_url: str) -> None:
    async with known_rig(engine_url) as rig:
        rig.add("a")
        kept: list[KnownItems] = []

        async def look(source: Source, ext: str) -> None:
            kept.append(source.known)

        connector_of(rig).in_permissions = look

        async def later(checkpoint: Any) -> None:
            if connector_of(rig).views[:-1]:  # an earlier call's view, read during a later one
                with pytest.raises(KnownItemsUnavailable):
                    await connector_of(rig).views[0].known.lookup(["a"])

        rig.connector.hooks["changes"] = later
        await rig.sync()
        rig.backend.change("a", b"two")
        await rig.sync()
        views = connector_of(rig).views
        assert len(views) == 2
        assert len(kept) == 4  # each new content is read twice (M12-104)
        for view in [*kept, *(source.known for source in views)]:
            with pytest.raises(KnownItemsUnavailable):
                await view.lookup(["a"])
            with pytest.raises(KnownItemsUnavailable):
                await view.live_after(None, 1)


async def test_a_call_that_raises_closes_its_view(rig: Rig) -> None:
    kept: list[Source] = []

    async def failing_call() -> None:
        async with known_binding.viewing(
            make_source(source_id=rig.source_id),
            known_binding.own_connection(rig.pool.connection),
        ) as bound:
            kept.append(bound)
            raise RuntimeError("the call failed")

    with pytest.raises(RuntimeError):
        await failing_call()
    with pytest.raises(KnownItemsUnavailable):
        await kept[0].known.lookup(["a"])


async def test_concurrent_reads_in_a_batch_are_serialised(engine_url: str) -> None:
    async with known_rig(engine_url) as rig:
        rig.add("a")
        await rig.sync()
        results: list[Any] = []

        async def many(checkpoint: Any) -> None:
            source = connector_of(rig).views[-1]
            results.extend(await asyncio.gather(*(source.known.lookup(["a"]) for _ in range(8))))

        rig.connector.hooks["changes"] = many
        await rig.sync()
        assert len(results) == 8
        assert all(list(r) == ["a"] for r in results)


async def test_closing_waits_for_a_read_in_flight() -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def slow() -> AsyncIterator[Any]:
        entered.set()
        await release.wait()
        raise psycopg.OperationalError("synthetic")
        yield  # pragma: no cover

    async def call() -> asyncio.Task[Any]:
        async with known_binding.viewing(make_source(), slow) as bound:
            task = asyncio.create_task(bound.known.lookup(["a"]))
            await entered.wait()
        return task

    outer = asyncio.create_task(call())
    await entered.wait()
    done, _ = await asyncio.wait({outer}, timeout=0.05)
    assert not done, "the binding closed while a read was in flight"
    release.set()
    task = await asyncio.wait_for(outer, 5)
    with pytest.raises(KnownItemsUnavailable):
        await task


async def test_own_connection_reads_are_read_only(rig: Rig) -> None:
    async with known_binding.own_connection(rig.pool.connection)() as conn:
        cursor = await conn.execute("SHOW transaction_read_only")
        assert await cursor.fetchone() == ("on",)
        cursor = await conn.execute("SHOW transaction_isolation")
        assert await cursor.fetchone() == ("read committed",)


async def test_reconcile_reads_each_on_a_short_connection(engine_url: str) -> None:
    async with known_rig(engine_url) as rig:
        rig.add("a")
        await rig.sync()
        counting = Counting(rig.env.connect)
        counting.install(rig)
        held: list[tuple[int, int, int]] = []

        async def read(source: Source, ext: str) -> None:
            before = counting.held
            taken = counting.taken
            await source.known.lookup([ext])
            await source.known.live_after(None, 5)
            held.append((before, counting.held, counting.taken - taken))

        connector_of(rig).in_permissions = read

        async def discovered() -> None:
            source = connector_of(rig).views[-1]  # not this call's view: closed
            with pytest.raises(KnownItemsUnavailable):
                await source.known.lookup(["a"])

        rig.connector.hooks["discovered"] = discovered
        await rig.reconcile()
        assert held == [(0, 0, 2)]


async def test_reconcile_discover_reads_the_view(engine_url: str) -> None:
    found: list[list[str]] = []

    class Reading(Known):
        async def discover(self, source: Source) -> Any:
            found.append(await live_ids(source))
            return await super().discover(source)

    async with make_rig(engine_url, connector_cls=Reading) as rig:
        rig.add("a")
        await rig.sync()
        await rig.reconcile()
        assert found == [["a"]]


async def test_reconcile_results_are_those_without_the_view(engine_url: str) -> None:
    states: list[list[tuple[Any, ...]]] = []
    for cls in (Known, None):
        kwargs: dict[str, Any] = {} if cls is None else {"connector_cls": cls}
        async with make_rig(engine_url, **kwargs) as rig:
            for ext in ("a", "b", "c"):
                rig.add(ext, f"v1 {ext}".encode())
            await rig.sync()
            rig.add("d", b"new")
            rig.backend.change("b", b"v2")
            rig.backend.delete("c")
            await rig.reconcile()
            rows = await rig.rows(
                "SELECT external_id, path, deleted_at IS NOT NULL, current_revision_id IS NULL "
                "FROM assets WHERE source_id = %s ORDER BY external_id",
                rig.source_id,
            )
            evidence = [(await rig.current_evidence(e))[0] for e in ("a", "b", "d")]
            states.append([*rows, tuple(evidence)])
    assert states[0] == states[1]


# --- criterion 6: two sources -----------------------------------------------------------------


async def test_each_sources_view_is_its_own(engine_url: str) -> None:
    async with known_rig(engine_url) as first, known_rig(engine_url) as second:
        first.add("same", b"one", path="first/same.txt")
        second.add("same", b"two", path="second/same.txt")
        second.add("only", b"three")
        await first.sync()
        await second.sync()
        mine, theirs = await view_of(first), await view_of(second)
        assert list(mine) == ["same"]
        assert mine["same"].path == "first/same.txt"
        assert theirs["same"].path == "second/same.txt"
        assert mine["same"].source_revision != theirs["same"].source_revision
        assert connector_of(second).seen_by_changes[-1] == []  # the first batch saw nothing
        await second.sync()
        assert connector_of(second).seen_by_changes[-1] == ["only", "same"]


# --- criterion 7: fail closed -------------------------------------------------------------------


def break_the_page_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(known, "_FIRST", "SELECT no_such_column FROM assets WHERE %s = %s")


async def test_a_database_error_in_a_view_read_leaves_the_batch_usable(
    engine_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connector (the fake's sweep) catches the error and reports its changes without
    deletions: the batch transaction is still usable and commits them."""
    async with make_rig(engine_url, connector_cls=Sweeping) as rig:
        rig.add("a")
        await rig.sync()
        rig.backend.remove("a")
        rig.add("b")
        break_the_page_read(monkeypatch)
        await rig.sync()
        assert (await rig.asset("a"))[2] is False  # no deletion from a view that cannot answer
        assert (await rig.asset("b"))[2] is False  # the batch committed
        assert [r[1] for r in await rig.runs()] == ["succeeded", "succeeded"]


async def test_an_unanswered_read_that_propagates_fails_the_run_with_nothing_committed(
    engine_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Propagates(Known):
        async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
            await source.known.live_after(None, 1)
            return await FakeConnector.changes(self, source, checkpoint)

    async with make_rig(engine_url, connector_cls=Propagates) as rig:
        rig.add("a")
        break_the_page_read(monkeypatch)
        with pytest.raises(KnownItemsUnavailable):
            await rig.sync()
        assert await rig.checkpoint() is None
        assert await rig.rows("SELECT 1 FROM assets") == []
        assert [r[1] for r in await rig.runs()] == ["failed"]


async def test_a_fake_without_a_view_deletes_nothing_and_grants_nothing() -> None:
    backend = FakeBackend()
    connector = FakeConnector(backend, use_known=True)
    backend.add("a", "a.txt", b"one", principals=["public"])
    source = make_source()
    await connector.changes(source, None)
    backend.remove("a")
    batch = await connector.changes(source, Checkpoint("1"))
    assert batch.changes == ()
    assert len(backend.events) == 1
    backend.add("a", "a.txt", b"one", principals=["public"])
    with pytest.raises(PermissionUnknown):
        await connector.permissions(source, ItemRef("a"))
