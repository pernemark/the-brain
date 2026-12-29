"""The ``reconcile`` handler without a concurrent sync (criterion 9; M01-9 1, 3, 4; M02-8 11, 12).

Real PostgreSQL, the fake connector and store. The races with a sync that commits while a reconcile
reads are in ``test_reconcile_concurrent.py``. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import psycopg
import pytest

from brain.core.catalog import assets, checkpoints, failures
from brain.core.connector_api import (
    ConnectorError,
    ContractViolation,
    ItemDenied,
    ItemGone,
    PermissionUnknown,
)
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio

LEAK = "LEAK-CANARY-61aa"


def kinds(found: list[tuple[str, str]]) -> list[str]:
    return [kind for kind, _ in found]


async def run_counts(rig: Rig) -> dict[str, Any]:
    return (await rig.runs())[-1][2]


async def count_rows(rig: Rig, table: str) -> int:
    return int((await rig.rows(f"SELECT count(*) FROM {table}"))[0][0])


# --- criterion 9: three dropped events -------------------------------------------------------


async def test_reconcile_repairs_three_dropped_events(rig: Rig) -> None:
    for ext in ("a", "b", "c", "d"):
        rig.add(ext, f"v1 {ext}".encode(), "g")
    await rig.sync()
    checkpoint = await rig.checkpoint()
    rig.add("e", b"v1 e", "g")  # dropped event 1: an addition
    rig.backend.change("b", b"v2 b")  # dropped event 2: a new version
    rig.backend.delete("c")  # dropped event 3: a deletion
    await rig.reconcile()
    assert await rig.checkpoint() == checkpoint  # reconcile never moves the sync's checkpoint
    assert (await rig.asset("e"))[2] is False
    assert (await rig.current_revision("e"))[1] == "fetched"
    assert len(await rig.revisions("b")) == 2
    assert (await rig.asset("c"))[2] is True  # deleted
    assert (await rig.asset("a"))[2] is False
    assert (await rig.asset("d"))[2] is False
    counts = await run_counts(rig)
    assert (counts["added"], counts["changed"], counts["deleted"]) == (1, 1, 1)
    assert counts.get("skipped_concurrent", 0) == 0
    assert (await rig.runs())[-1][:2] == ("reconcile", "succeeded")
    assert await rig.sees("e")
    assert not await rig.sees("c")


async def test_reconcile_repairs_a_dropped_rename(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    first = await rig.asset("a")
    rig.backend.rename("a", "docs/moved/a.txt")
    await rig.reconcile()
    assert (await rig.asset("a"))[1] == "docs/moved/a.txt"
    assert (await rig.asset("a"))[0] == first[0]  # the same asset
    assert kinds(await rig.changes("a"))[-1] == "renamed"


async def test_reconcile_refreshes_the_evidence_of_every_item_a_silent_change_included(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    await rig.sync()
    rig.backend.set_permissions("a", [rig.principal("h")])  # no change event
    await rig.reconcile()
    assert await rig.current_evidence("a") == ("known", [rig.principal("h")])
    assert not await rig.sees("a", "g")
    assert await rig.sees("a", "h")
    assert len(await rig.evidence_rows("b")) == 2  # refreshed too
    assert sorted(rig.connector.permission_reads[-2:]) == ["a", "b"]


async def test_an_unchanged_catalog_gets_no_content_write_only_evidence(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    before = await rig.changes("a")
    fetches = len(rig.connector.fetched)
    await rig.reconcile()
    assert await rig.changes("a") == before  # no change row, no refetch
    assert len(rig.connector.fetched) == fetches
    assert len(await rig.evidence_rows("a")) == 2


async def test_deleted_assets_and_tombstones_the_source_does_not_list_get_no_write(
    rig: Rig,
) -> None:
    rig.add("gone", b"one", "g")
    await rig.sync()
    rig.backend.delete("gone")
    await rig.sync()  # a deleted asset
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        await assets.apply_change(
            conn, assets.Change(rig.source_id, "tomb", "deleted", "t1")
        )  # a tombstone: created already deleted
    before = [await count_rows(rig, t) for t in ("asset_changes", "permission_evidence")]
    await rig.reconcile()
    assert [await count_rows(rig, t) for t in ("asset_changes", "permission_evidence")] == before
    assert (await run_counts(rig)).get("skipped_concurrent", 0) == 0
    assert (await run_counts(rig)).get("deleted", 0) == 0


async def test_a_tombstone_the_source_lists_is_repaired_with_the_fetched_path_and_revision(
    rig: Rig,
) -> None:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        await assets.apply_change(conn, assets.Change(rig.source_id, "t", "deleted", "t1"))
    assert (await rig.asset("t"))[1] == "t"  # a tombstone keeps its external id as path
    rig.add("t", b"content", "g")
    await rig.reconcile()
    found = await rig.asset("t")
    assert found[2] is False
    assert found[1] == "docs/t.txt"
    assert (await rig.current_revision("t"))[1] == "fetched"
    assert await rig.sees("t")
    assert kinds(await rig.changes("t")) == ["deleted", "restored"]


async def test_a_source_that_lists_a_deleted_asset_restores_it_under_the_new_read(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.delete("a")
    await rig.sync()
    rig.add("a", b"two", "h")  # back at the source, g revoked: no event reaches the sync
    rig.backend.events.clear()  # the dropped events
    await rig.reconcile()
    assert (await rig.asset("a"))[2] is False
    assert await rig.current_evidence("a") == ("known", [rig.principal("h")])
    assert not await rig.sees("a", "g")
    assert await rig.sees("a", "h")
    assert (await run_counts(rig)).get("skipped_concurrent", 0) == 0


# --- amendment M01-9 1: per-run keys, retries, re-ingest -------------------------------------


async def test_the_keys_are_per_run_so_a_later_run_repairs_again(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.delete("a")
    await rig.reconcile("reconcile:k1")
    assert (await rig.asset("a"))[2] is True
    rig.add("a", b"two", "g")
    await rig.reconcile("reconcile:k2")
    assert (await rig.asset("a"))[2] is False  # a fixed key would have blocked the repair
    keys = [key for _, key in await rig.changes("a") if key.startswith("reconcile:")]
    assert len(keys) == len(set(keys)) == 2
    assert all(key.split(":")[2] in ("deleted", "added") for key in keys)


async def test_a_retried_job_reuses_its_run_row_and_its_keys(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.reconcile("reconcile:same-job")
    first = await rig.rows("SELECT id FROM sync_runs WHERE kind = 'reconcile'")
    rows_before = [await count_rows(rig, t) for t in ("asset_changes", "asset_revisions")]
    await rig.reconcile("reconcile:same-job")  # the retry
    assert await rig.rows("SELECT id FROM sync_runs WHERE kind = 'reconcile'") == first
    assert [await count_rows(rig, t) for t in ("asset_changes", "asset_revisions")] == rows_before
    await rig.reconcile("reconcile:other-job")
    assert len(await rig.rows("SELECT id FROM sync_runs WHERE kind = 'reconcile'")) == 2


async def test_an_item_recorded_failed_is_fetched_again_by_every_reconcile_until_it_is_fetched(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    rig.connector.fail_fetch["a"] = ConnectorError("down")
    await rig.sync()
    assert (await rig.current_revision("a"))[1] == "failed"
    await rig.reconcile()  # still failing: tried again, still failed
    assert rig.connector.fetched.count("a") == 2
    assert (await rig.current_revision("a"))[1] == "failed"
    del rig.connector.fail_fetch["a"]
    await rig.reconcile()
    assert rig.connector.fetched.count("a") == 3
    assert (await rig.current_revision("a"))[1] == "fetched"
    await rig.reconcile()
    assert rig.connector.fetched.count("a") == 3  # fetched: not fetched again


async def test_an_asset_without_a_current_revision_is_ingested(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        await assets.apply_change(  # a live asset that has no revision (a skipped item, say)
            conn, assets.Change(rig.source_id, "a", "added", "x1", path="docs/a.txt")
        )
    await rig.reconcile()
    assert (await rig.current_revision("a"))[1] == "fetched"


async def test_a_latest_failed_change_makes_reconcile_fetch_the_item_again(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    revision = rig.backend.events[0].revision
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        await failures.record_failed(  # a failure record over a fetched revision (not downgraded)
            conn,
            rig.source_id,
            "a",
            "k-failed",
            path="docs/a.txt",
            reason="X",
            source_revision=revision,
        )
    fetches = len(rig.connector.fetched)
    await rig.reconcile()
    assert len(rig.connector.fetched) == fetches + 1
    assert kinds(await rig.changes("a"))[-1] == "changed"
    await rig.reconcile()
    assert len(rig.connector.fetched) == fetches + 1  # the latest change is not failed any more


async def test_a_denied_item_is_recorded_once_and_fetched_again_by_each_reconcile(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    rig.connector.fail_fetch["a"] = ItemDenied("denied")
    await rig.reconcile()
    assert [r[1:] for r in await rig.revisions("a")] == [("denied", "denied")]
    assert await rig.current_evidence("a") == ("error", [])  # M12-100 amendment 1
    logged = await rig.changes("a")
    await rig.reconcile()
    assert rig.connector.fetched == ["a", "a"]  # M12-26: the source may answer now
    assert [r[1:] for r in await rig.revisions("a")] == [("denied", "denied")]
    assert await rig.current_evidence("a") == ("error", [])
    assert await rig.changes("a") == logged


async def test_item_gone_from_reconcile_own_fetch_is_a_missing_item(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")
    rig.connector.fail_fetch["a"] = ItemGone("gone")
    reads = len(rig.connector.permission_reads)
    await rig.reconcile()
    assert (await rig.asset("a"))[2] is True
    assert len(rig.connector.permission_reads) == reads  # no read, no evidence for it
    assert next(k for _, k in await rig.changes("a", "deleted")).endswith(":deleted")
    assert (await run_counts(rig))["deleted"] == 1


async def test_a_new_item_that_is_gone_when_fetched_is_not_created(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    rig.connector.fail_fetch["a"] = ItemGone("gone")
    await rig.reconcile()
    assert await rig.rows("SELECT count(*) FROM assets") == [(0,)]


# --- amendment M02-8 12: discovered items without a revision; collections --------------------


async def test_a_skipped_item_with_a_revision_gets_a_skipped_revision_and_without_none(
    rig: Rig,
) -> None:
    rig.backend.collection("repo-1", "Repo One")
    rig.backend.add(
        "with", "docs/with.txt", b"big", principals=[rig.principal("g")], collection="repo-1"
    )
    rig.backend.add("without", "docs/without.txt", b"big2", principals=[rig.principal("g")])
    rig.backend.skipped["with"] = "too_big"
    rig.backend.skipped["without"] = "too_big"
    rig.connector.without_revision.add("without")
    await rig.reconcile()
    assert [r[1:] for r in await rig.revisions("with")] == [("skipped", "too_big")]
    assert await rig.revisions("without") == []  # nothing to record without a revision
    without = await rig.asset("without")
    assert without[1] == "docs/without.txt"
    assert without[3] is None
    assert rig.connector.fetched == []  # skipped items are never fetched
    await rig.reconcile()
    assert [r[1:] for r in await rig.revisions("with")] == [("skipped", "too_big")]  # no new row
    assert kinds(await rig.changes("with")) == ["added"]
    names = await rig.rows(
        "SELECT external_id, name FROM collections WHERE source_id = %s", rig.source_id
    )
    assert names == [("repo-1", "Repo One")]


async def test_a_skipped_item_whose_source_revision_moves_gets_the_new_skipped_revision(
    rig: Rig,
) -> None:
    rig.add("a", b"big", "g")
    rig.backend.skipped["a"] = "too_big"
    await rig.reconcile()
    rig.backend.change("a", b"bigger")
    await rig.reconcile()
    assert [r[1:] for r in await rig.revisions("a")] == [
        ("skipped", "too_big"),
        ("skipped", "too_big"),
    ]
    assert len(await rig.changes("a")) == 2


async def test_the_collections_discover_reports_are_written_with_their_names(rig: Rig) -> None:
    rig.backend.collection("c1", "First")
    rig.backend.collection("c2", "Second")
    rig.add("a")
    await rig.reconcile()
    rows = await rig.rows(
        "SELECT external_id, name FROM collections WHERE source_id = %s ORDER BY 1", rig.source_id
    )
    assert rows == [("c1", "First"), ("c2", "Second")]


# --- amendment M01-9 4: unreadable permissions in reconcile ----------------------------------


@pytest.mark.parametrize(
    ("failure", "status"),
    [(PermissionUnknown("unreadable"), "unknown"), (RuntimeError(LEAK), "error")],
)
async def test_a_failed_read_in_reconcile_is_unreadable_evidence_not_the_old_grant(
    rig: Rig, failure: Exception, status: str
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    assert await rig.sees("a")
    rig.connector.fail_permissions["a"] = failure
    await rig.reconcile()
    assert await rig.current_evidence("a") == (status, [])
    assert not await rig.sees("a")
    assert LEAK not in repr(await rig.evidence_rows("a"))


# --- the run row and failures of the run -----------------------------------------------------


async def test_discover_failing_fails_the_run_and_writes_nothing(rig: Rig) -> None:
    rig.add("a")

    async def broken(source: Any) -> Any:
        raise ContractViolation(LEAK)

    rig.connector.discover = broken  # type: ignore[method-assign]
    with pytest.raises(ContractViolation):
        await rig.reconcile()
    assert await count_rows(rig, "assets") == 0
    assert [(r[1], r[2]) for r in await rig.runs()] == [
        ("failed", {"error_class": "ContractViolation"})
    ]


async def test_a_disabled_source_is_not_reconciled(rig: Rig) -> None:
    await rig.rows("UPDATE sources SET enabled = false WHERE id = %s", rig.source_id)
    rig.add("a")
    await rig.reconcile()
    assert await rig.runs() == []


async def test_the_writes_are_chunked_by_the_batch_size(
    engine_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_rig(engine_url, sync_batch_size=2) as small:
        for index in range(5):
            small.add(f"i{index}")
        locks = 0
        real = checkpoints.lock

        async def counting(*args: Any, **kwargs: Any) -> Any:
            nonlocal locks
            locks += 1
            return await real(*args, **kwargs)

        monkeypatch.setattr(checkpoints, "lock", counting)
        await small.reconcile()
        assert locks == 4  # write transactions of two, two and one items, then the pass note
        assert await count_rows(small, "assets") == 5
        small.backend.delete("i0")
        small.backend.delete("i1")
        small.backend.delete("i2")
        locks = 0
        await small.reconcile()
        assert locks == 4  # two listed items in one, three missing in two, then the pass note
        assert (await small.runs())[-1][2]["deleted"] == 3


async def test_a_reconcile_never_touches_its_own_jobs_row(rig: Rig) -> None:
    seen: list[str] = []
    real = psycopg.AsyncConnection.execute

    async def spy(self: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(query.decode() if isinstance(query, bytes) else str(query))
        return await real(self, query, *args, **kwargs)

    rig.add("a")
    psycopg.AsyncConnection.execute = spy  # type: ignore[method-assign]
    try:
        await rig.reconcile()
    finally:
        psycopg.AsyncConnection.execute = real  # type: ignore[method-assign]
    assert len(seen) > 10
    assert [q for q in seen if " jobs" in q.lower()] == []


async def test_a_reconcile_logs_nothing_but_counts_when_it_skips_items(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """With nothing skipped there is no warning; the warning text carries only ids and a count."""
    rig.add("a")
    with caplog.at_level(logging.WARNING, logger="brain.core.reconcile"):
        await rig.reconcile()
    assert [r for r in caplog.records if r.name == "brain.core.reconcile"] == []


async def test_cancelling_a_reconcile_is_not_recorded_as_a_failure(rig: Rig) -> None:
    """Mutation: ``except BaseException`` in the handler (the run row would be ``failed``)."""
    rig.add("a")
    entered = asyncio.Event()

    async def hang(ext: str) -> None:
        entered.set()
        await asyncio.Event().wait()

    rig.connector.hooks["fetch"] = hang
    task = asyncio.create_task(rig.reconcile())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [(r[0], r[1], r[2]) for r in await rig.runs()] == [("reconcile", "running", {})]
    assert await count_rows(rig, "assets") == 0
