"""What a sync does when an item or a batch fails (M01-9 8, M02-8 9 and 10, M02-10 9 and 12).

Per item (the batch goes on): a ``CatalogError`` for a change that is not a deletion goes to the
failure record. Whole batch (rolled back with its checkpoint, the job retries): a deletion or an
``ItemGone`` deletion that raises, a failure record that raises, an unavailable store, any other
exception. Real PostgreSQL, the fake connector and store. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from brain.core.catalog import assets, checkpoints, evidence, failures, revisions
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.revisions import RevisionInput
from brain.core.connector_api import (
    CheckedConnector,
    ItemGone,
    PermissionEvidence,
    Principal,
)
from brain.core.content_store import ContentStoreUnavailable
from brain.core.job_types import read_clock
from tests.core.engine_support import Rig

pytestmark = pytest.mark.anyio

LEAK = "LEAK-CANARY-9b2d"


async def count(rig: Rig, table: str) -> int:
    return int((await rig.rows(f"SELECT count(*) FROM {table}"))[0][0])


async def poison(rig: Rig, ext: str, content: bytes) -> None:
    """Store a revision under the source revision ``content`` will have, with another hash: the
    sync's revision for it raises ``RevisionConflict`` (a real one, no patching)."""
    asset_id = (await rig.asset(ext))[0]
    source_revision = "sha256-" + __import__("hashlib").sha256(content).hexdigest()
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        await revisions.record(
            conn, asset_id, RevisionInput(source_revision, content_hash="0" * 64)
        )


def raising(original: Callable[..., Any], when: Callable[..., bool], error: Exception) -> Any:
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        if when(*args, **kwargs):
            raise error
        return await original(*args, **kwargs)

    return wrapper


# --- per item: the failure record ------------------------------------------------------------


async def test_a_revision_conflict_item_is_failed_with_error_evidence_and_the_batch_goes_on(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    await rig.sync()
    assert await rig.sees("a")
    rig.backend.change("a", b"three")
    await poison(rig, "a", b"three")
    rig.add("c", b"four", "g")
    await rig.sync()
    assert await rig.current_evidence("a") == ("error", [])  # not the grant
    assert not await rig.sees("a")
    assert await rig.changes("a", "failed") == [("failed", "event-3")]
    assert await rig.checkpoint() == "4"  # the batch committed with its other items
    assert (await rig.current_revision("c"))[1] == "fetched"
    assert await rig.sees("c")
    assert (await rig.runs())[-1][2]["failed"] == 1


async def test_replaying_the_failed_batch_changes_no_row(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"three")
    await poison(rig, "a", b"three")
    await rig.sync()
    tables = ("asset_changes", "asset_revisions", "permission_evidence", "assets")
    before = [await count(rig, table) for table in tables]
    await rig.rows(
        "UPDATE sync_checkpoints SET checkpoint = to_jsonb('1'::text) WHERE source_id = %s",
        rig.source_id,
    )
    await rig.sync()  # the failed key is a no-op, and so is its evidence
    assert [await count(rig, table) for table in tables] == before
    assert await rig.current_evidence("a") == ("error", [])


async def test_a_new_item_whose_added_raises_invalid_input_is_failed_in_its_collection(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``InvalidInput`` is injected from ``apply_change`` for this one item (no connector-valid
    input makes it raise while the failure record accepts the item)."""
    rig.backend.collection("repo-1", "Repo One")
    rig.backend.add(
        "bad", "docs/bad.txt", b"x", principals=[rig.principal("g")], collection="repo-1"
    )
    rig.add("ok", b"y", "g")
    monkeypatch.setattr(
        assets,
        "apply_change",
        raising(
            assets.apply_change,
            lambda _conn, change: change.external_id == "bad" and change.kind != "deleted",
            InvalidInput("injected"),
        ),
    )
    await rig.sync()
    row = await rig.one(
        "SELECT c.external_id FROM assets a JOIN collections c ON c.id = a.collection_id "
        "WHERE a.source_id = %s AND a.external_id = 'bad'",
        rig.source_id,
    )
    assert row == "repo-1"
    assert [r[1:] for r in await rig.revisions("bad")] == [("failed", "InvalidInput")]
    assert (await rig.current_revision("bad"))[1] == "failed"
    assert await rig.changes("bad") == [("failed", "event-1")]
    assert await rig.current_evidence("bad") == ("error", [])
    assert not await rig.sees("bad")
    assert (await rig.current_revision("ok"))[1] == "fetched"
    assert await rig.checkpoint() == "2"


async def test_a_platform_principal_past_the_contract_leaves_the_item_failed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``service:name/x`` is injected past ``CheckedConnector`` (a monkeypatched result, as the
    contract refuses it): ``evidence.record`` raises ``InvalidInput``, the item is failed with
    ``error`` evidence, and the principal is never stored."""
    rig.add("a", b"one", "g")

    async def forged(self: Any, source: Any, ref: Any) -> PermissionEvidence:
        forged_evidence = PermissionEvidence([], read_clock(rig.clock))
        # the constructor refuses it too: build the value around the contract
        object.__setattr__(forged_evidence, "principals", frozenset({Principal("service:name/x")}))
        return forged_evidence

    monkeypatch.setattr(CheckedConnector, "permissions", forged)
    await rig.sync()
    assert await rig.current_evidence("a") == ("error", [])
    assert (await rig.current_revision("a"))[1] == "failed"  # nothing fetched is current
    assert await rig.changes("a", "failed") == [("failed", "event-1")]
    assert await rig.rows(
        "SELECT count(*) FROM permission_evidence WHERE 'service:name/x' = ANY(principals)"
    ) == [(0,)]


async def test_a_restore_whose_evidence_fails_stays_deleted_with_a_failed_row(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.delete("a")
    await rig.sync()
    rig.add("a", b"two", "h")  # re-created: an ``added`` event, a restore
    asset_id = (await rig.asset("a"))[0]
    monkeypatch.setattr(
        evidence,
        "record",
        raising(evidence.record, lambda _c, asset, *_a, **_k: asset == asset_id, InvalidInput("x")),
    )
    await rig.sync()
    assert (await rig.asset("a"))[2] is True  # the restore was rolled back with its savepoint
    assert await rig.changes("a", "failed") == [("failed", "event-3")]
    assert await rig.checkpoint() == "3"  # the batch and its checkpoint committed
    assert not await rig.sees("a", "h")
    # a deleted asset gets no evidence from the failure record: only the first sync's row
    assert len(await rig.evidence_rows("a")) == 1


async def test_a_restore_records_the_new_read_and_the_old_grant_is_gone(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.delete("a")
    await rig.sync()
    assert (await rig.asset("a"))[2] is True
    rig.add("a", b"two", "h")  # restored under other principals: g was revoked
    await rig.sync()
    assert [kind for kind, _ in await rig.changes("a")][-1] == "restored"
    assert (await rig.asset("a"))[2] is False
    assert await rig.current_evidence("a") == ("known", [rig.principal("h")])
    assert not await rig.sees("a", "g")
    assert await rig.sees("a", "h")


# --- whole batch: rolled back with its checkpoint --------------------------------------------


@pytest.mark.parametrize("error", [RuntimeError(LEAK), InvalidInput("injected")])
async def test_a_deletion_that_raises_rolls_the_batch_back_and_hides_the_item(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.delete("a")
    rig.add("c", b"new", "g")
    monkeypatch.setattr(
        assets,
        "apply_change",
        raising(assets.apply_change, lambda _c, change: change.kind == "deleted", error),
    )
    with pytest.raises(type(error)):
        await rig.sync()
    assert await rig.checkpoint() == "1"  # not moved
    assert await count(rig, "assets") == 1  # c is not committed
    assert (await rig.asset("a"))[2] is False  # not deleted: the batch rolled back
    assert await rig.current_evidence("a") == (
        "error",
        [],
    )  # M02-8 9: hidden after the first attempt
    assert not await rig.sees("a")
    last = (await rig.runs())[-1]
    assert last[1] == "failed"
    assert last[2] == {"error_class": type(error).__name__}
    assert LEAK not in repr(await rig.runs())


async def test_an_item_gone_whose_deletion_raises_rolls_the_batch_back(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")
    rig.connector.fail_fetch["a"] = ItemGone("gone")
    monkeypatch.setattr(
        assets,
        "apply_change",
        raising(
            assets.apply_change, lambda _c, change: change.kind == "deleted", RuntimeError("x")
        ),
    )
    with pytest.raises(RuntimeError):
        await rig.sync()
    assert await rig.checkpoint() == "1"
    assert (await rig.asset("a"))[2] is False
    assert await rig.current_evidence("a") == ("error", [])


async def test_a_failure_record_that_raises_rolls_the_batch_back_and_hides_the_item(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"three")
    await poison(rig, "a", b"three")
    rig.add("c", b"new", "g")
    monkeypatch.setattr(
        failures,
        "record_failed",
        raising(failures.record_failed, lambda *_a, **_k: True, RuntimeError("injected")),
    )
    with pytest.raises(RuntimeError, match="injected"):
        await rig.sync()
    assert await rig.checkpoint() == "1"
    assert await count(rig, "assets") == 1
    assert await rig.current_evidence("a") == ("error", [])
    assert not await rig.sees("a")


async def test_a_store_that_is_unavailable_writes_no_error_evidence_for_anyone(rig: Rig) -> None:
    """M02-8 9: a failure not tied to one item hides nothing (the grant stays current)."""
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")

    async def down(data: bytes, media_type: str) -> Any:
        raise ContentStoreUnavailable

    rig.store.put = down  # type: ignore[method-assign]
    with pytest.raises(ContentStoreUnavailable):
        await rig.sync()
    assert await rig.current_evidence("a") == ("known", [rig.principal("g")])
    assert await rig.checkpoint() == "1"


async def test_a_rolled_back_batch_leaves_a_finished_run_row_with_the_error_class(
    rig: Rig,
) -> None:
    """An error of the database in the ledger's step of a ``put``: a refusal of the store does not
    roll the batch back (``test_ingest_refused``)."""
    rig.add("a")

    async def down(data: bytes, media_type: str) -> Any:
        raise psycopg.OperationalError

    rig.store.put = down  # type: ignore[method-assign]
    with pytest.raises(psycopg.OperationalError):
        await rig.sync()
    assert await rig.rows(
        "SELECT status, finished_at IS NOT NULL, counts FROM sync_runs WHERE source_id = %s",
        rig.source_id,
    ) == [("failed", True, {"error_class": "OperationalError"})]


class Poisoned(Exception):
    pass


# --- cancellation is never swallowed ---------------------------------------------------------


async def test_cancelling_a_sync_is_not_recorded_as_a_failure(rig: Rig) -> None:
    rig.add("a")
    entered = asyncio.Event()

    async def hang(ext: str) -> None:
        entered.set()
        await asyncio.Event().wait()

    rig.connector.hooks["fetch"] = hang
    task = asyncio.create_task(rig.sync())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await rig.checkpoint() is None
    assert await count(rig, "assets") == 0
    assert [(r[1], r[2]) for r in await rig.runs()] == [("running", {})]  # nothing swallowed


async def test_a_checkpoint_that_cannot_be_saved_rolls_the_items_back_with_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 4: the items and the checkpoint commit together or not at all. Mutation: the
    checkpoint is saved on another connection after the batch commits (the items stay)."""
    rig.add("a")
    monkeypatch.setattr(
        checkpoints, "save", raising(checkpoints.save, lambda *_a, **_k: True, Poisoned("x"))
    )
    with pytest.raises(Poisoned):
        await rig.sync()
    assert await count(rig, "assets") == 0
    assert await count(rig, "asset_revisions") == 0
    assert await rig.checkpoint() is None


@pytest.mark.parametrize("where", ["fail_fetch", "fail_permissions"])
async def test_a_cancellation_raised_by_the_connector_is_never_an_item_failure(
    rig: Rig, where: str
) -> None:
    rig.add("a")
    getattr(rig.connector, where)["a"] = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await rig.sync()
    assert await count(rig, "asset_revisions") == 0
    assert await count(rig, "permission_evidence") == 0
    assert await rig.checkpoint() is None


# --- the engine writes evidence for an item it identified, nothing else ----------------------


async def test_the_hide_step_never_raises_and_the_original_error_is_the_one_seen(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.delete("a")
    monkeypatch.setattr(
        assets,
        "apply_change",
        raising(assets.apply_change, lambda _c, change: change.kind == "deleted", Poisoned("x")),
    )
    monkeypatch.setattr(
        evidence,
        "record_unreadable",
        raising(evidence.record_unreadable, lambda *_a, **_k: True, RuntimeError("hide failed")),
    )
    with pytest.raises(Poisoned):
        await rig.sync()
    assert await rig.current_evidence("a") == (
        "known",
        [rig.principal("g")],
    )  # nothing more written
