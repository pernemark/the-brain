"""Coverage in the situations the M02-5 reviews left open: replays, retries, races between a
reconcile and a sync, and a cancelled run (M02-6 amendment M02-11 2 and the carried-over notes).

Coverage follows the catalog: a state changes only with a catalog change that was applied, in the
same savepoint. A replayed key, a skipped (``skipped_concurrent``) item and a cancelled run leave it
alone. Each test says which mutation turns it red. Real PostgreSQL, the fake connector and store.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from brain.core import item_writes, reconcile_write
from brain.core.catalog import assets, evidence, runs, snapshot
from brain.core.catalog.errors import InvalidInput
from brain.core.connector_api import ConnectorError, ItemGone
from brain.testing.fake_connector import revision_of
from tests.core.coverage_support import check, state_of, states
from tests.core.engine_support import Rig, reconcile_between

pytestmark = pytest.mark.anyio

INDEXED = ("indexed", None)


def inject_after_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """An error after the reconcile's first write transaction committed: the run's first
    ``set_counts`` (which follows each commit) raises once."""
    real = runs.set_counts
    fired = False

    async def once(*args: Any, **kwargs: Any) -> None:
        nonlocal fired
        if not fired:
            fired = True
            raise RuntimeError("injected after the write transaction")
        await real(*args, **kwargs)

    monkeypatch.setattr(runs, "set_counts", once)


async def rewind(rig: Rig) -> None:
    await rig.rows(
        "UPDATE sync_checkpoints SET checkpoint = NULL WHERE source_id = %s", rig.source_id
    )


# --- a deletion found by fetch, again (M12-16) -------------------------------------------------


async def gone_then_restored(rig: Rig) -> None:
    """Event 1 of x is found gone at ``fetch`` (a tombstone under ``gone:event-1``), a reconcile
    restores x, and the checkpoint is forgotten, so the next sync lists event 1 again."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ItemGone("gone")
    await rig.sync()
    assert await states(rig) == {}
    del rig.connector.fail_fetch["x"]
    await rig.reconcile()  # the source lists x: restored and indexed
    assert (await rig.asset("x"))[2] is False
    assert await states(rig) == {"x": INDEXED}
    rig.connector.fail_fetch["x"] = ItemGone("gone again")
    await rewind(rig)


async def test_a_gone_event_listed_again_after_a_restore_removes_the_asset_and_its_row(
    rig: Rig,
) -> None:
    """Mutation: apply the second deletion under ``gone:<change_key>`` (x stays live)."""
    await gone_then_restored(rig)
    await rig.sync()
    assert (await rig.asset("x"))[2] is True
    assert await states(rig) == {}
    assert (await check(rig))["total"] == 0


async def test_a_deletion_whose_key_is_logged_does_not_remove_the_row_of_a_live_asset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second line behind the key checks of ``ingest_item``: they are made to miss the logged
    key (patched, said so: under the checkpoint lock no real sequence does), so ``apply_change``
    finds it and applies nothing, and the coverage follows the catalog.
    Mutation: record the ``deleted`` event whatever ``applied`` says (the live asset loses its
    row and the sum rule breaks)."""
    await gone_then_restored(rig)

    async def missed(*args: Any) -> bool:
        return False

    monkeypatch.setattr(snapshot, "key_logged", missed)
    await rig.sync()
    assert (await rig.asset("x"))[2] is False
    assert await states(rig) == {"x": INDEXED}
    assert (await check(rig))["total"] == 1


# --- retried reconcile jobs -------------------------------------------------------------------


async def test_a_retried_missing_item_deletion_leaves_the_state_a_sync_gave_the_asset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: record ``deleted`` on a replayed key (the live asset Y has no row)."""
    rig.add("y", b"one", "g")
    await rig.sync()
    rig.backend.delete("y")
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # deletes Y (and its row), then fails
    assert await states(rig) == {}
    rig.add("y", b"two", "g")
    await rig.sync()  # restores Y: discovered, then indexed
    assert await states(rig) == {"y": INDEXED}
    rig.backend.delete("y")  # deleted at the source without an event
    await rig.reconcile("reconcile:job")  # the retry replays its deleted key: Y stays live
    assert (await rig.asset("y"))[2] is False
    assert await states(rig) == {"y": INDEXED}  # the sync's state; the evidence is hidden
    assert not await rig.sees("y", "g")
    assert (await check(rig))["total"] == 1
    await rig.reconcile("reconcile:next")  # a new run deletes it under its own key
    assert await states(rig) == {}
    assert (await check(rig))["total"] == 0


async def test_a_retried_repair_added_does_not_resurrect_coverage_for_a_deleted_asset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("x", b"one", "g")
    await rig.sync()
    rig.backend.delete("x")
    await rig.sync()
    rig.add("x", b"two", "h")
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # restores X (a row), then fails
    assert await states(rig) == {"x": INDEXED}
    rig.backend.delete("x")
    await rig.sync()  # the sync applies X's deleted: no row
    rig.add("x", b"three", "h")
    await rig.reconcile("reconcile:job")  # the retry replays its restore key: X stays deleted
    assert (await rig.asset("x"))[2] is True
    assert await states(rig) == {}
    await check(rig)
    await rig.reconcile("reconcile:next")  # a later run restores X: indexed again
    assert await states(rig) == {"x": INDEXED}
    await check(rig)


async def test_a_retried_reingest_does_not_overwrite_the_state_a_sync_gave_the_asset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: record the outcome of a replayed re-ingest (its failed fetch makes X ``failed``
    over the sync's ``indexed``)."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # re-ingests X (fails again), then fails
    assert await state_of(rig, "x") == ("failed", "ConnectorError")
    rig.backend.change("x", b"two")
    rig.connector.fail_fetch.pop("x")
    await rig.sync()  # r2 fetched
    assert await state_of(rig, "x") == INDEXED
    rig.connector.fail_fetch["x"] = ConnectorError("down again")
    await rig.reconcile("reconcile:job")  # the retry re-ingests X under the same key: a replay
    assert await state_of(rig, "x") == INDEXED
    await check(rig)


async def test_a_retried_refresh_does_not_overwrite_the_state_a_sync_gave_the_asset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retried job re-applies ``reconcile:<run>:changed`` (a replay: the catalog is untouched),
    and its denied fetch must not make X ``denied`` over the ``indexed`` a sync gave it since.
    Mutation: record the outcome of a replayed re-ingest in ``reconcile_write._apply``."""
    rig.add("x", b"one", "g")
    await rig.sync()
    rig.backend.change("x", b"two")  # no sync: only the reconcile sees r2
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # applies ``changed`` r2, then fails
    assert await state_of(rig, "x") == INDEXED
    rig.backend.change("x", b"three")
    await rig.sync()  # r3 fetched
    rig.backend.change("x", b"four")
    rig.backend.denied.add("x")  # the retry re-ingests X under the same key, and is denied
    await rig.reconcile("reconcile:job")
    assert await state_of(rig, "x") == INDEXED
    await check(rig)


async def test_reconcile_coverage_is_written_inside_the_savepoint_of_its_item(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that fails after the catalog change and its coverage rolls both back, and the
    failure record that follows (replayed on a retry) writes nothing: the state a sync gave the
    asset in between stays. The retried attempt is denied, so a coverage write that left the
    savepoint would make X ``denied``.
    Mutation: write the outcome after the savepoint block, whatever happened inside it."""
    real = item_writes.record_read

    async def failing_read(conn: Any, asset_id: Any, read: Any, counts: Any) -> None:
        raise InvalidInput("injected in the evidence write")

    rig.add("x", b"one", "g")
    await rig.sync()
    rig.backend.change("x", b"two")  # no sync: only the reconcile sees r2
    monkeypatch.setattr(reconcile_write, "record_read", failing_read)
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # the item is recorded failed, then the run stops
    assert await state_of(rig, "x") == ("failed", "InvalidInput")
    assert await rig.current_revision("x") == (revision_of(b"two"), "failed")  # the record only
    assert [r for r in await rig.revisions("x") if r[1] == "fetched"] == [
        (revision_of(b"one"), "fetched", None)
    ]  # the savepoint's own fetched r2 was rolled back
    monkeypatch.setattr(reconcile_write, "record_read", real)
    rig.backend.change("x", b"three")
    await rig.sync()  # r3 fetched
    assert await state_of(rig, "x") == INDEXED
    monkeypatch.setattr(reconcile_write, "record_read", failing_read)
    rig.backend.change("x", b"four")  # not synced: the retry sees r4, and X denied
    rig.backend.denied.add("x")
    await rig.reconcile("reconcile:job")  # fails in the same place; its failure record replays
    assert await state_of(rig, "x") == INDEXED
    await check(rig)


async def test_a_retried_failure_record_does_not_overwrite_the_state_a_sync_gave_the_asset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: record ``failed`` when the failure record's key was already logged."""
    rig.add("x", b"one", "g")
    await rig.sync()
    real = evidence.record

    async def failing(conn: Any, asset: Any, *args: Any, **kwargs: Any) -> Any:
        raise InvalidInput("injected")

    monkeypatch.setattr(evidence, "record", failing)
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # the failure record commits, then the run fails
    assert await state_of(rig, "x") == ("failed", "InvalidInput")
    monkeypatch.setattr(evidence, "record", real)
    rig.backend.change("x", b"two")
    await rig.sync()  # the sync fetches r2
    assert await state_of(rig, "x") == INDEXED
    monkeypatch.setattr(evidence, "record", failing)
    await rig.reconcile("reconcile:job")  # the retry: the failure record's key is logged
    assert await state_of(rig, "x") == INDEXED
    await check(rig)


# --- reconcile's own writes -------------------------------------------------------------------


async def test_reconcile_restores_creates_and_deletes_with_their_coverage(rig: Rig) -> None:
    rig.add("keep", b"one", "g")
    rig.add("gone", b"two", "g")
    rig.add("back", b"three", "g")
    await rig.sync()
    rig.backend.delete("back")
    await rig.sync()
    rig.backend.delete("gone")  # deleted without an event
    rig.add("back", b"four", "g")  # listed again: a restore
    rig.add("new", b"five", "g")  # added without an event
    await rig.reconcile()
    assert await states(rig) == {"keep": INDEXED, "back": INDEXED, "new": INDEXED}
    assert (await check(rig))["total"] == 3


async def test_an_item_gone_from_reconciles_own_fetch_loses_its_row(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")
    rig.connector.fail_fetch["a"] = ItemGone("gone")
    await rig.reconcile()
    assert (await rig.asset("a"))[2] is True
    assert await states(rig) == {}
    await check(rig)


async def test_a_failure_record_in_reconcile_gives_failed_with_the_reason_code(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``InvalidInput`` is injected from ``apply_change`` for X (said so: no connector input makes
    it raise while the failure record accepts it)."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()
    del rig.connector.fail_fetch["x"]
    real = assets.apply_change

    async def failing(conn: Any, change: Any) -> Any:
        if change.external_id == "x" and change.kind != "deleted":
            raise InvalidInput("injected")
        return await real(conn, change)

    monkeypatch.setattr(assets, "apply_change", failing)
    await rig.reconcile()
    assert await state_of(rig, "x") == ("failed", "InvalidInput")
    await check(rig)


async def test_a_failure_record_for_an_item_reconcile_only_refreshes_gives_failed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("x", b"one", "g")
    await rig.sync()
    real = evidence.record

    async def failing(conn: Any, asset: Any, *args: Any, **kwargs: Any) -> Any:
        raise InvalidInput("injected")

    monkeypatch.setattr(evidence, "record", failing)
    await rig.reconcile()  # nothing to re-ingest: only the evidence is refreshed, and it fails
    monkeypatch.setattr(evidence, "record", real)
    assert await state_of(rig, "x") == ("failed", "InvalidInput")
    await check(rig)
    rig.backend.change("x", b"two")
    await rig.sync()
    assert await state_of(rig, "x") == INDEXED


# --- races with a sync: reconcile writes no coverage for a changed item -------------------------


async def test_an_item_a_sync_created_and_deleted_between_gets_no_row_from_reconcile(
    rig: Rig,
) -> None:
    """Mutation: drop the snapshot comparison (the repair ``added`` makes X live, with a row)."""
    rig.add("x", b"one", "g")  # at the source, not in the catalog

    async def between() -> None:
        await rig.sync()
        rig.backend.delete("x")
        await rig.sync()

    await reconcile_between(rig, "permissions_read", between)
    assert (await rig.asset("x"))[2] is True
    assert await states(rig) == {}
    await check(rig)


async def test_an_item_created_between_keeps_the_state_the_sync_gave_it(rig: Rig) -> None:
    """Mutation: drop the absent-from-snapshot rule (reconcile's r1 ``indexed`` replaces it)."""
    rig.add("z", b"one", "g")

    async def between() -> None:
        rig.backend.change("z", b"two")
        rig.backend.denied.add("z")  # the sync records r2 as denied
        await rig.sync()

    await reconcile_between(rig, "permissions_read", between)
    assert await state_of(rig, "z") == ("denied", "denied")
    await check(rig)


async def test_a_missing_item_a_sync_deleted_between_gets_no_second_removal(rig: Rig) -> None:
    rig.add("y", b"one", "g")
    rig.add("w", b"two", "g")
    await rig.sync()
    rig.backend.delete("y")

    async def between() -> None:
        await rig.sync()

    await reconcile_between(rig, "discovered", between)
    assert await states(rig) == {"w": INDEXED}
    await check(rig)


# --- a cancelled run ---------------------------------------------------------------------------


@pytest.mark.parametrize("run", ["sync", "reconcile"])
async def test_a_cancelled_run_leaves_the_coverage_as_it_was_and_the_run_row_running(
    rig: Rig, run: str
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    before = await states(rig)
    rig.backend.change("a", b"two")
    rig.add("b", b"three", "g")
    entered = asyncio.Event()

    async def hang(ext: str) -> None:
        entered.set()
        await asyncio.Event().wait()

    rig.connector.hooks["fetch"] = hang
    task = asyncio.create_task(rig.sync() if run == "sync" else rig.reconcile())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await states(rig) == before  # the batch transaction rolled back with its coverage
    assert [r[1] for r in await rig.runs()][-1] == "running"  # an M12 sweep follow-up (status.md)
    await check(rig)
    del rig.connector.hooks["fetch"]
    await rig.sync()
    assert await states(rig) == {"a": INDEXED, "b": INDEXED}
