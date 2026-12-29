"""Reconcile against syncs that commit while it reads (amendment M02-11 10, parts a to h).

Reconcile reads (``discover``, ``fetch``, ``permissions``) before it holds the source's checkpoint
lock, so a sync can commit in between. A fake hook stops the reconcile after its reads (or after
``discover``) and a test runs syncs, purges or source changes during the pause. "``G`` does not see
it" is ``brain.permissions.evaluator.decide`` for a subject holding ``G``. Every test names the
mutation that turns it red; the pull request lists the result of each. Real PostgreSQL, the fake
connector and store. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.core.catalog import assets, evidence, failures, runs
from brain.core.catalog.errors import InvalidInput, UnknownAsset
from brain.core.connector_api import ConnectorError
from brain.testing.fake_connector import revision_of
from tests.core.engine_support import Pause, Rig, reconcile_between

pytestmark = pytest.mark.anyio


def kinds(found: list[tuple[str, str]]) -> list[str]:
    return [kind for kind, _ in found]


def reconcile_keys(found: list[tuple[str, str]]) -> list[str]:
    return [key for _, key in found if key.startswith("reconcile:")]


async def last_counts(rig: Rig) -> dict[str, Any]:
    return [run for run in await rig.runs() if run[0] == "reconcile"][-1][2]


async def purge(rig: Rig, ext: str) -> None:
    """What a purge (M12) does: the asset's row goes, with its history (the cascade)."""
    await rig.rows(
        "DELETE FROM assets WHERE source_id = %s AND external_id = %s", rig.source_id, ext
    )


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


def patch_record(
    monkeypatch: pytest.MonkeyPatch,
    asset_id: Callable[[], UUID],
    error: Exception,
    armed: list[bool],
) -> None:
    """``evidence.record`` raises ``error`` for one asset while ``armed[0]`` (a monkeypatch on real
    PostgreSQL: the engine's own write for this asset fails)."""
    real = evidence.record

    async def patched(conn: Any, asset: UUID, *args: Any, **kwargs: Any) -> Any:
        if armed[0] and asset == asset_id():
            raise error
        return await real(conn, asset, *args, **kwargs)

    monkeypatch.setattr(evidence, "record", patched)


# --- revocation between ----------------------------------------------------------------------


async def test_revocation_between_a_sync_that_read_a_grant_and_a_reconcile_that_read_the_revocation(
    rig: Rig,
) -> None:
    """Mutation: skip the evidence write for changed items (the sync's grant stays current)."""
    rig.add("x", b"one", "g")
    # one read, else the sync's second read sees the revocation and records nobody (M12-104)
    rig.backend.at_one_moment = True
    gate = Pause()
    rig.connector.hooks["permissions_read"] = gate
    syncing = asyncio.create_task(rig.sync())
    await asyncio.wait_for(
        gate.reached.wait(), 20
    )  # the sync read the grant to g (t0), uncommitted
    rig.backend.set_permissions("x", [rig.principal("h")])  # the source revokes, silently

    async def between() -> None:
        gate.release()
        await syncing  # the sync commits

    await reconcile_between(rig, "permissions_read", between)  # reads the revocation at t1
    assert (await last_counts(rig))["skipped_concurrent"] == 1
    assert reconcile_keys(await rig.changes("x")) == []
    # M12-100 decision 7: the reconcile's read only takes away, and nobody is in both
    assert await rig.current_evidence("x") == ("error", [])
    assert not await rig.sees("x", "g")
    assert not await rig.sees("x", "h")
    await rig.reconcile()
    assert await rig.sees("x", "h")


# --- deleted between -------------------------------------------------------------------------


async def test_an_item_deleted_between_is_not_made_live_again_and_the_warning_names_ids_only(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """Mutation: drop the snapshot comparison (the repair ``added`` makes X live again)."""
    rig.add("x", b"one", "g")  # at the source, not in the catalog

    async def between() -> None:
        await rig.sync()  # applies X's added
        rig.backend.delete("x")
        await rig.sync()  # applies X's deleted

    with caplog.at_level(logging.WARNING, logger="brain.core.reconcile"):
        await reconcile_between(rig, "permissions_read", between)
    assert (await rig.asset("x"))[2] is True
    assert kinds(await rig.changes("x")) == ["added", "deleted"]
    assert len(await rig.evidence_rows("x")) == 1  # the sync's; reconcile wrote none
    assert len(await rig.revisions("x")) == 1
    assert (await last_counts(rig))["skipped_concurrent"] == 1
    warned = [r for r in caplog.records if r.name == "brain.core.reconcile"]
    assert len(warned) == 1
    assert warned[0].fields == {"source_id": str(rig.source_id), "count": 1}  # type: ignore[attr-defined]


# --- newer revision between ------------------------------------------------------------------


async def test_a_newer_revision_between_stays_current(rig: Rig) -> None:
    """Mutation: drop the snapshot comparison (reconcile's older revision r1 becomes current)."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()  # X has a failed current revision r1
    del rig.connector.fail_fetch["x"]

    async def between() -> None:
        rig.backend.change("x", b"two")  # r2
        await rig.sync()

    await reconcile_between(rig, "permissions_read", between)  # reconcile fetched r1
    assert await rig.current_revision("x") == (revision_of(b"two"), "fetched")
    assert sorted(r[:2] for r in await rig.revisions("x")) == sorted(
        [(revision_of(b"one"), "failed"), (revision_of(b"two"), "fetched")]
    )
    assert reconcile_keys(await rig.changes("x")) == []
    assert (await last_counts(rig))["skipped_concurrent"] == 1


# --- deleted and re-added between ------------------------------------------------------------


async def test_deleted_and_re_added_between_differs_only_by_the_change_count(rig: Rig) -> None:
    """Mutation: drop only the change-count comparison (reconcile writes a change for X)."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()  # failed current revision r1
    del rig.connector.fail_fetch["x"]
    before = await rig.asset("x")

    async def between() -> None:
        rig.backend.delete("x")
        await rig.sync()
        rig.add("x", b"one", "g")  # the same content: the same source revision r1
        rig.connector.fail_fetch["x"] = ConnectorError("down")  # the sync fails to fetch it again
        await rig.sync()

    await reconcile_between(rig, "permissions_read", between)
    after = await rig.asset("x")
    assert (after[0], after[2], after[3]) == (before[0], False, before[3])  # only the count moved
    assert kinds(await rig.changes("x")) == ["added", "deleted", "restored"]
    assert reconcile_keys(await rig.changes("x")) == []
    assert len(await rig.revisions("x")) == 1
    assert (await last_counts(rig))["skipped_concurrent"] == 1


async def test_a_rename_between_is_not_written_back(rig: Rig) -> None:
    """A sync's rename changes neither ``deleted_at`` nor the current revision, only the count.
    Mutation: drop only the change-count comparison (reconcile renames X back to the old path)."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()  # failed: reconcile will re-ingest it
    del rig.connector.fail_fetch["x"]

    async def between() -> None:
        rig.backend.rename("x", "docs/moved/x.txt")
        rig.connector.fail_fetch["x"] = ConnectorError("down")
        await rig.sync()

    await reconcile_between(rig, "discovered", between)  # discover listed the old path
    assert (await rig.asset("x"))[1] == "docs/moved/x.txt"
    assert reconcile_keys(await rig.changes("x")) == []
    assert (await last_counts(rig))["skipped_concurrent"] == 1


# --- created between -------------------------------------------------------------------------


async def test_an_item_created_between_keeps_the_syncs_revision(rig: Rig) -> None:
    """Mutation: drop the absent-from-snapshot rule (reconcile's r1 becomes current)."""
    rig.add("z", b"one", "g")

    async def between() -> None:
        rig.backend.change("z", b"two")
        await rig.sync()  # fetches the current content, r2

    await reconcile_between(rig, "permissions_read", between)  # reconcile fetched r1
    assert await rig.current_revision("z") == (revision_of(b"two"), "fetched")
    assert [r[0] for r in await rig.revisions("z")] == [revision_of(b"two")]
    assert reconcile_keys(await rig.changes("z")) == []
    assert (await last_counts(rig))["skipped_concurrent"] == 1


# --- missing-item deletion -------------------------------------------------------------------


async def test_a_missing_item_a_sync_already_deleted_gets_no_second_change(rig: Rig) -> None:
    """Mutation: exempt the missing-item pass from the comparison (a second change for Y)."""
    rig.add("y", b"one", "g")
    await rig.sync()
    rig.backend.delete("y")  # an unsynced deletion: discover does not list Y
    evidence_before = len(await rig.evidence_rows("y"))

    async def between() -> None:
        await rig.sync()  # applies Y's deleted

    await reconcile_between(rig, "discovered", between)
    assert kinds(await rig.changes("y")) == ["added", "deleted"]  # the sync's, nothing of reconcile
    assert len(await rig.evidence_rows("y")) == evidence_before
    assert (await last_counts(rig))["skipped_concurrent"] == 1


async def test_a_missing_item_the_sync_recreated_and_the_source_deleted_again_is_left_alone(
    rig: Rig,
) -> None:
    """Y is changed and live at the re-read and not listed: nothing is written for it (no read was
    made). Mutation: exempt the missing-item pass from the comparison (reconcile deletes Y)."""
    rig.add("y", b"one", "g")
    await rig.sync()
    rig.backend.delete("y")

    async def between() -> None:
        rig.add("y", b"two", "g")  # the source re-created it
        await rig.sync()  # the sync applies the deletion and the restore, a new revision
        rig.backend.delete("y")  # and deleted it again before reconcile resumes

    await reconcile_between(rig, "discovered", between)
    assert (await rig.asset("y"))[2] is False
    assert reconcile_keys(await rig.changes("y")) == []
    assert len(await rig.evidence_rows("y")) == 2  # the first sync's and the restore's, no more
    assert len(await rig.revisions("y")) == 2
    assert (await last_counts(rig))["skipped_concurrent"] == 1


# --- purged between --------------------------------------------------------------------------


async def test_an_asset_purged_between_gets_no_write_and_the_run_succeeds(rig: Rig) -> None:
    rig.add("x", b"one", "g")
    rig.add("n", b"new", "g")
    await rig.sync()
    await purge(rig, "n")  # n is in the source and gone from the catalog: reconcile re-creates it
    rig.add("p", b"p", "g")  # a new item, written by this run

    async def between() -> None:
        await purge(rig, "x")

    await reconcile_between(rig, "permissions_read", between)
    assert await rig.rows(
        "SELECT external_id FROM assets WHERE source_id = %s ORDER BY 1", rig.source_id
    ) == [("n",), ("p",)]  # x is not created again; the others are written
    assert (await last_counts(rig))["skipped_concurrent"] == 1
    assert (await rig.runs())[-1][1] == "succeeded"


async def test_an_asset_purged_and_re_created_gets_reconciles_revocation_on_its_new_id(
    rig: Rig,
) -> None:
    """Mutation: look the asset up by the snapshot's id (the write raises ``UnknownAsset``, the
    item is skipped and the sync's grant stays current on the new id)."""
    rig.add("x", b"one", "g")
    await rig.sync()
    old_id = (await rig.asset("x"))[0]

    async def between() -> None:
        await purge(rig, "x")
        await rig.rows(
            "UPDATE sync_checkpoints SET checkpoint = NULL WHERE source_id = %s", rig.source_id
        )
        await rig.sync()  # re-creates X (a new id); its read, a grant to g, is before reconcile's
        rig.backend.set_permissions("x", [rig.principal("h")])  # revoked: reconcile will read it

    await reconcile_between(rig, "discovered", between)
    assert (await rig.asset("x"))[0] != old_id
    # M12-100 decision 7: the reconcile's read only takes away, and nobody is in both
    assert await rig.current_evidence("x") == ("error", [])
    assert not await rig.sees("x", "g")
    assert not await rig.sees("x", "h")
    assert (await last_counts(rig))["skipped_concurrent"] == 1
    assert (await rig.runs())[-1][1] == "succeeded"


# --- purged during the write -----------------------------------------------------------------


async def test_unknown_asset_during_the_write_is_skipped_never_a_failure_record(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``evidence.record`` raises ``UnknownAsset`` for X through a monkeypatch (the lock makes the
    real race impossible). Mutations: drop the ``UnknownAsset`` branch, or catch ``CatalogError``
    before it (a ``failed`` row and ``error`` evidence are written for X)."""
    rig.add("x", b"one", "g")
    await rig.sync()
    before = await rig.asset("x")
    rows_before = (await rig.changes("x"), await rig.evidence_rows("x"))
    rig.add("n", b"new", "g")
    armed = [True]
    patch_record(monkeypatch, lambda: before[0], UnknownAsset("unknown asset"), armed)
    await rig.reconcile()
    assert await rig.asset("x") == before
    assert (await rig.changes("x"), await rig.evidence_rows("x")) == rows_before
    assert (await rig.current_revision("n"))[1] == "fetched"  # the other items are written
    assert (await last_counts(rig))["skipped_concurrent"] == 1
    assert (await rig.runs())[-1][1] == "succeeded"


# --- failure record in reconcile -------------------------------------------------------------


async def test_a_failure_in_reconciles_write_is_a_failure_record_not_the_read_grant(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``InvalidInput`` is injected from ``apply_change`` for X (said so: no connector input makes
    it raise while the failure record accepts it). The read grants G with a ``read_at`` later than
    the injected clock. Mutation: record reconcile's read after the failure record."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()  # failed revision: reconcile re-ingests it
    del rig.connector.fail_fetch["x"]
    rig.connector.read_at["x"] = rig.clock() + timedelta(minutes=30)  # later than the clock
    real = assets.apply_change

    async def failing(conn: Any, change: Any) -> Any:
        if change.external_id == "x" and change.kind != "deleted":
            raise InvalidInput("injected")
        return await real(conn, change)

    monkeypatch.setattr(assets, "apply_change", failing)
    await rig.reconcile()
    assert await rig.current_evidence("x") == ("error", [])
    keys = reconcile_keys(await rig.changes("x", "failed"))
    assert len(keys) == 1
    assert keys[0].endswith(":failed")
    assert not await rig.sees("x", "g")
    assert (await rig.runs())[-1][1] == "succeeded"
    assert (await last_counts(rig))["failed"] == 1


# --- own writes and unchanged ----------------------------------------------------------------


async def test_own_writes_an_item_needing_both_is_written_once_without_a_false_skip(
    rig: Rig,
) -> None:
    """Mutation: write the revision and the evidence in two transactions with a comparison before
    each (the second is counted ``skipped_concurrent``)."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()
    del rig.connector.fail_fetch["x"]
    rig.backend.set_permissions("x", [rig.principal("h")])  # an evidence refresh as well
    await rig.reconcile()
    assert await rig.current_revision("x") == (revision_of(b"one"), "fetched")
    assert await rig.current_evidence("x") == ("known", [rig.principal("h")])
    assert (await last_counts(rig)).get("skipped_concurrent", 0) == 0


async def test_unchanged_catalog_gets_every_repair_and_nothing_is_skipped(rig: Rig) -> None:
    """Mutation: treat every item as changed (nothing is repaired and the count is not 0)."""
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.add("b", b"new", "g")
    rig.backend.delete("a")
    await rig.reconcile()
    assert (await rig.asset("b"))[2] is False
    assert (await rig.asset("a"))[2] is True
    assert (await last_counts(rig)).get("skipped_concurrent", 0) == 0


# --- evidence write fails on a changed item --------------------------------------------------


async def test_a_failing_evidence_write_on_a_changed_item_records_error_evidence_only(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``InvalidInput`` is injected from reconcile's ``evidence.record`` (said so). Mutations: send
    the item through the failure record (a ``failed`` row of reconcile exists); skip the ``error``
    write (the sync's grant stays current and G sees X)."""
    rig.add("x", b"one", "g")
    await rig.sync()
    armed = [False]
    patch_record(monkeypatch, lambda: asset_id, InvalidInput("injected"), armed)
    asset_id = (await rig.asset("x"))[0]

    async def between() -> None:
        rig.backend.change("x", b"two")
        await rig.sync()  # r2, with a grant to g read before reconcile's read
        armed[0] = True

    await reconcile_between(rig, "discovered", between)
    assert await rig.current_revision("x") == (revision_of(b"two"), "fetched")
    assert reconcile_keys(await rig.changes("x")) == []
    assert len(await rig.revisions("x")) == 2
    assert await rig.current_evidence("x") == ("error", [])
    assert not await rig.sees("x", "g")
    assert (await last_counts(rig))["skipped_concurrent"] == 1
    assert (await rig.runs())[-1][1] == "succeeded"


async def test_unknown_asset_while_writing_the_evidence_of_a_changed_item_is_left_alone(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``UnknownAsset`` is injected from ``evidence.record`` (said so): the asset vanished under
    the evidence write. Nothing is written and nothing fails. Mutation: ``UnknownAsset`` goes to
    the ``error`` evidence path like any other ``CatalogError`` (an ``error`` row is written)."""
    rig.add("x", b"one", "g")
    await rig.sync()
    armed = [False]
    asset_id = (await rig.asset("x"))[0]
    patch_record(monkeypatch, lambda: asset_id, UnknownAsset("injected"), armed)

    async def between() -> None:
        rig.backend.change("x", b"two")
        await rig.sync()
        armed[0] = True

    await reconcile_between(rig, "discovered", between)
    assert (await last_counts(rig)).get("evidence_unreadable", 0) == 0
    assert (await rig.current_evidence("x"))[0] == "known"  # the sync's, untouched
    assert (await rig.runs())[-1][1] == "succeeded"


# --- retries ---------------------------------------------------------------------------------


async def test_a_retried_reconcile_replays_its_key_and_a_later_run_restores(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: derive the keys from the attempt as well as the run (the retry restores X)."""
    rig.add("x", b"one", "g")
    await rig.sync()
    rig.backend.delete("x")
    await rig.sync()  # X is deleted, its current evidence is the grant to g
    rig.add("x", b"two", "h")
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # restores X, then fails
    assert (await rig.asset("x"))[2] is False
    rig.backend.delete("x")
    await rig.sync()  # the sync applies X's deleted ...
    rig.add("x", b"three", "h")  # ... and the source creates it again: the retry lists it
    evidence_before = len(await rig.evidence_rows("x"))
    await rig.reconcile("reconcile:job")  # the retry
    assert (await rig.asset("x"))[2] is True  # its own key is replayed: X stays deleted
    assert len(await rig.evidence_rows("x")) == evidence_before  # no evidence from the retry
    assert not await rig.sees("x", "h")
    assert len(reconcile_keys(await rig.changes("x"))) == 1
    await rig.reconcile("reconcile:next")  # a later run: new keys
    assert (await rig.asset("x"))[2] is False
    assert await rig.current_evidence("x") == ("known", [rig.principal("h")])
    assert await rig.sees("x", "h")


async def test_a_retried_reingest_records_the_retrys_read_not_the_syncs_grant(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry's fetch fails again and its read is later than the sync's grant read.
    Mutation: skip the evidence write when the re-ingest is a replay (the grant stays current)."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # re-ingests X (fails again), then fails
    rig.backend.change("x", b"two")
    await rig.sync()  # the sync records a grant to g (read before the retry's read)
    assert await rig.sees("x", "g")
    rig.backend.set_permissions("x", [rig.principal("h")])  # g is revoked at the source
    changes = await rig.changes("x")
    revisions = await rig.revisions("x")
    await rig.reconcile("reconcile:job")  # the retry re-ingests X under the same key
    assert await rig.changes("x") == changes  # no new change row
    assert await rig.revisions("x") == revisions  # no new revision
    assert await rig.current_evidence("x") == ("known", [rig.principal("h")])
    assert not await rig.sees("x", "g")
    assert (await rig.runs())[-1][1] == "succeeded"


async def test_a_retried_missing_item_deletion_hides_an_asset_a_sync_restored(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: skip the ``error`` write when the ``deleted`` is a replay (G sees Y)."""
    rig.add("y", b"one", "g")
    await rig.sync()
    rig.backend.delete("y")
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # deletes Y, then fails
    assert (await rig.asset("y"))[2] is True
    rig.add("y", b"two", "g")
    await rig.sync()  # restores Y with a grant to g
    assert await rig.sees("y", "g")
    rig.backend.delete("y")  # deleted again at the source, without a sync
    changes = await rig.changes("y")
    await rig.reconcile("reconcile:job")  # the retry does not list Y
    assert await rig.changes("y") == changes  # no new change row
    assert (await rig.asset("y"))[2] is False
    assert await rig.current_evidence("y") == ("error", [])
    assert not await rig.sees("y", "g")
    assert (await last_counts(rig))["replayed_live"] == 1
    assert (await rig.runs())[-1][1] == "succeeded"
    await rig.reconcile("reconcile:next")  # the next run (new keys) deletes it
    assert (await rig.asset("y"))[2] is True


async def test_a_retried_failure_record_writes_error_evidence_on_every_attempt(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: return from the failure record before the ``error`` write when its key is already
    logged (the sync's grant stays current and G sees X)."""
    rig.add("x", b"one", "g")
    await rig.sync()
    asset_id = (await rig.asset("x"))[0]
    armed = [True]
    patch_record(monkeypatch, lambda: asset_id, InvalidInput("injected"), armed)
    inject_after_write(monkeypatch)
    with pytest.raises(RuntimeError, match="after the write"):
        await rig.reconcile("reconcile:job")  # the failure record is committed, then the run fails
    armed[0] = False
    rig.backend.change("x", b"two")
    await rig.sync()  # a grant to g with a read_at later than the first attempt's error evidence
    assert await rig.sees("x", "g")
    sync_read_at = max(row[2] for row in await rig.evidence_rows("x"))
    armed[0] = True
    await rig.reconcile("reconcile:job")  # the retry: the same failure again
    assert len(reconcile_keys(await rig.changes("x", "failed"))) == 1  # one failed row of the run
    status, principals = await rig.current_evidence("x")
    assert (status, principals) == ("error", [])
    assert max(row[2] for row in await rig.evidence_rows("x")) >= sync_read_at
    assert not await rig.sees("x", "g")


# --- whole write transaction: a raising deletion or failure record ---------------------------


async def test_a_missing_item_deletion_that_raises_fails_the_run_and_hides_the_item(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("y", b"one", "g")
    rig.add("w", b"two", "g")
    await rig.sync()
    rig.backend.delete("y")
    rig.add("n", b"new", "g")
    real = assets.apply_change

    async def failing(conn: Any, change: Any) -> Any:
        if change.external_id == "y" and change.kind == "deleted":
            raise RuntimeError("LEAK-CANARY-61aa")
        return await real(conn, change)

    monkeypatch.setattr(assets, "apply_change", failing)
    with pytest.raises(RuntimeError, match="LEAK"):
        await rig.reconcile()
    assert (await rig.asset("y"))[2] is False  # the write transaction rolled back
    # the listed items were written in an earlier write transaction, which stays committed
    assert await rig.rows("SELECT count(*) FROM assets WHERE external_id = 'n'") == [(1,)]
    assert await rig.current_evidence("y") == ("error", [])  # hidden at once (M02-8 9)
    assert not await rig.sees("y", "g")
    # the counts of the committed earlier chunk, plus the class name and never the text
    assert (await rig.runs())[-1][1:] == (
        "failed",
        {"added": 1, "fetched": 1, "error_class": "RuntimeError"},
    )


async def test_a_failure_record_that_raises_in_reconcile_fails_the_run_and_hides_the_item(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()
    del rig.connector.fail_fetch["x"]
    real = assets.apply_change

    async def failing(conn: Any, change: Any) -> Any:
        if change.external_id == "x" and change.kind != "deleted":
            raise InvalidInput("injected")
        return await real(conn, change)

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the failure record failed")

    monkeypatch.setattr(assets, "apply_change", failing)
    monkeypatch.setattr(failures, "record_failed", broken)
    with pytest.raises(RuntimeError, match="failure record failed"):
        await rig.reconcile()
    assert await rig.current_evidence("x") == ("error", [])
    assert not await rig.sees("x", "g")
    assert (await rig.runs())[-1][1] == "failed"


async def test_the_database_state_never_leaves_a_live_asset_without_this_runs_evidence(
    rig: Rig,
) -> None:
    """After a clean reconcile every live asset the source lists has an evidence row read in the
    run (D5): the restore, the creation and the refresh all record one."""
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    await rig.sync()
    rig.backend.delete("a")
    await rig.sync()
    rig.add("a", b"three", "h")
    rig.add("c", b"four", "g")
    await rig.reconcile()
    run_started = (await rig.rows("SELECT started_at FROM sync_runs WHERE kind = 'reconcile'"))[0][
        0
    ]
    rows = await rig.rows(
        "SELECT a.external_id, e.read_at >= %s FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.source_id = %s AND a.deleted_at IS NULL ORDER BY 1",
        run_started,
        rig.source_id,
    )
    assert rows == [("a", True), ("b", True), ("c", True)]
