"""The ``sync`` handler on real PostgreSQL with the fake connector and store.

Criteria 4 to 8 and 10 of M02-5, and the amendments that concern what a sync records for an item
(M01-9 4, 5; M02-8 3, 4, 7, 13; M02-9 2, 3; M02-10 1, 11, 12; M02-11 1). The failures of a batch
are in ``test_ingest_failures.py``. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from brain.core import ingest
from brain.core.catalog import sources
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    ContractViolation,
    ItemDenied,
    ItemTooLarge,
    PermissionUnknown,
)
from brain.core.content_store import ContentStoreUnavailable
from brain.core.engine_source import Loaded, source_for
from brain.core.job_types import read_clock
from tests.core.engine_support import Rig, make_job, make_rig

pytestmark = pytest.mark.anyio

LEAK = "LEAK-CANARY-4c1e"
TABLES = ("asset_changes", "asset_revisions", "permission_evidence", "assets")


async def count(rig: Rig, table: str) -> int:
    return int((await rig.rows(f"SELECT count(*) FROM {table}"))[0][0])


async def rewind(rig: Rig) -> None:
    """Forget the checkpoint, so the next sync reads every event again (a replay)."""
    await rig.rows(
        "UPDATE sync_checkpoints SET checkpoint = NULL WHERE source_id = %s", rig.source_id
    )


# --- criterion 4: one transaction per batch, the checkpoint with the items it covers ---------


async def test_every_batch_commits_its_items_and_its_checkpoint_together(engine_url: str) -> None:
    async with make_rig(engine_url, page_size=2) as paged:
        for index in range(5):
            paged.add(f"i{index}", f"content {index}".encode())
        await paged.sync()
        assert await paged.checkpoint() == "5"
        assert paged.connector.checkpoints == [None, "2", "4"]  # one changes call per batch
        assert [(r[0], r[1], r[2]) for r in await paged.runs()] == [
            ("backfill", "succeeded", {"added": 5, "fetched": 5})
        ]


async def test_a_failure_in_a_batch_leaves_neither_its_items_nor_its_checkpoint(
    engine_url: str,
) -> None:
    """Three batches of two; the ledger's step of the fifth ``put`` meets an error of the database:
    batches 1 and 2 stay. A refusal of the store is no such failure (``test_ingest_refused``)."""
    async with make_rig(engine_url, page_size=2) as paged:
        for index in range(6):
            paged.add(f"i{index}", f"content {index}".encode())
        puts = 0
        real_put = paged.store.put

        async def failing_put(data: bytes, media_type: str) -> Any:
            nonlocal puts
            puts += 1
            if puts == 5:
                raise psycopg.OperationalError
            return await real_put(data, media_type)

        paged.store.put = failing_put  # type: ignore[method-assign]
        with pytest.raises(psycopg.OperationalError):
            await paged.sync()
        assert await paged.checkpoint() == "4"
        assert await count(paged, "assets") == 4  # the fifth item's batch left nothing
        paged.store.put = real_put  # type: ignore[method-assign]
        await paged.sync()
        assert await paged.checkpoint() == "6"
        assert await count(paged, "assets") == 6


async def test_the_next_sync_reads_the_committed_checkpoint(rig: Rig) -> None:
    rig.add("a")
    await rig.sync()
    rig.add("b")
    await rig.sync()
    assert rig.connector.checkpoints == [None, "1"]
    assert [r[0] for r in await rig.runs()] == ["backfill", "incremental"]


async def test_a_batch_larger_than_the_batch_size_fails_closed_with_nothing_committed(
    engine_url: str,
) -> None:
    async with make_rig(engine_url, sync_batch_size=2) as small:
        for index in range(3):
            small.add(f"i{index}")
        with pytest.raises(Exception, match="larger than the batch size"):
            await small.sync()
        assert await small.checkpoint() is None
        assert await count(small, "assets") == 0
        assert [(r[1], r[2]) for r in await small.runs()] == [
            ("failed", {"error_class": "BatchTooLarge"})
        ]


async def test_a_connector_that_says_more_without_progress_is_refused(rig: Rig) -> None:
    async def stuck(source: Any, checkpoint: Any) -> ChangeBatch:
        return ChangeBatch([], Checkpoint("7"), False)

    rig.connector.changes = stuck  # type: ignore[method-assign]
    with pytest.raises(Exception, match="made no progress"):
        async with asyncio.timeout(10):  # without the check this loops: the test fails, not hangs
            await rig.sync()
    assert await rig.checkpoint() == "7"  # the first batch moved it; the second is refused


# --- criterion 5: unreadable permissions are never the old grant -----------------------------


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (PermissionUnknown("the item's permissions cannot be read"), "unknown"),
        (RuntimeError(LEAK), "error"),
        (ConnectorError("cannot read"), "error"),
        (ContractViolation("forged"), "error"),
    ],
)
async def test_a_failed_permission_read_after_a_grant_is_not_the_old_grant(
    rig: Rig, failure: Exception, status: str
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    assert await rig.sees("a")
    rig.backend.change("a", b"two")
    rig.connector.fail_permissions["a"] = failure
    await rig.sync()
    assert await rig.current_evidence("a") == (status, [])  # no principals, nothing copied forward
    assert not await rig.sees("a")
    assert LEAK not in repr(await rig.evidence_rows("a"))


async def test_a_connector_read_ahead_of_the_platform_clock_does_not_outlive_a_failure(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    rig.connector.read_at["a"] = read_clock(rig.clock) + timedelta(minutes=30)  # ahead of the clock
    await rig.sync()
    rig.backend.change("a", b"two")
    rig.connector.fail_permissions["a"] = PermissionUnknown("unreadable")
    await rig.sync()
    assert (await rig.current_evidence("a"))[0] == "unknown"
    assert not await rig.sees("a")


async def test_a_stale_read_is_stored_not_current_and_counted(rig: Rig) -> None:
    """The read lacks the group of the earlier grant, so the item is hidden (M12-28 decision 6)."""
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")
    rig.backend.set_permissions("a", [rig.principal("h")])
    rig.backend.at_one_moment = True  # else a fixed read_at is a kept answer (M12-104)
    rig.connector.read_at["a"] = read_clock(rig.clock) - timedelta(hours=2)  # older than the grant
    await rig.sync()
    assert [row[:2] for row in await rig.evidence_rows("a")] == [
        ("known", [rig.principal("h")]),  # stored
        ("known", [rig.principal("g")]),
        ("unknown", []),
    ]
    assert await rig.current_evidence("a") == ("unknown", [])
    assert (await rig.runs())[-1][2]["evidence_not_current"] == 1


# --- criterion 6 and amendment M02-8 7: per-item outcomes ------------------------------------


async def test_a_denied_item_is_recorded_denied_and_nobody_sees_it(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    rig.connector.fail_fetch["a"] = ItemDenied("denied")
    await rig.sync()
    assert [r[1:] for r in await rig.revisions("a")] == [("denied", "denied")]
    assert (await rig.current_revision("b"))[1] == "fetched"  # the batch continued
    assert "a" not in rig.connector.permission_reads  # M12-100 amendment 1 (was M02-8 7)
    assert await rig.current_evidence("a") == ("error", [])
    assert await rig.checkpoint() == "2"


async def test_a_connector_error_on_one_item_records_failed_and_the_batch_continues(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    rig.backend.failing.add("a")
    await rig.sync()
    assert [r[1:] for r in await rig.revisions("a")] == [("failed", "ConnectorError")]
    assert (await rig.current_revision("b"))[1] == "fetched"
    assert await rig.current_evidence("a") == ("known", [rig.principal("g")])
    assert (await rig.runs())[0][2] == {"added": 2, "failed": 1, "fetched": 1}


class OwnError(ConnectorError):
    pass


async def test_the_reason_is_the_class_name_never_the_text(rig: Rig) -> None:
    rig.add("a")
    rig.connector.fail_fetch["a"] = OwnError(f"{LEAK} /secret/path principal x")
    await rig.sync()
    assert [r[1:] for r in await rig.revisions("a")] == [("failed", "OwnError")]
    assert LEAK not in repr(await rig.rows("SELECT * FROM asset_revisions"))
    assert LEAK not in repr(await rig.runs())


async def test_item_gone_is_applied_as_a_deletion_under_a_key_derived_from_the_event(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    rig.backend.delete("a")  # gone before the sync fetches the added event
    await rig.sync()
    assert await rig.changes("a") == [("deleted", "gone:event-1"), ("ignored", "event-2")]
    assert (await rig.asset("a"))[2] is True
    before = [await count(rig, table) for table in TABLES]
    await rewind(rig)  # replaying the checkpoint derives the same keys: a no-op
    await rig.sync()
    assert [await count(rig, table) for table in TABLES] == before


async def test_the_same_item_gone_in_two_events_logs_the_second_as_ignored(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")
    rig.backend.change("a", b"three")
    rig.backend.delete("a")
    await rig.sync()
    # both change events find the item gone: the first deletes, the second is ignored
    assert [kind for kind, _ in await rig.changes("a")] == [
        "added",
        "deleted",
        "ignored",
        "ignored",
    ]
    assert (await rig.changes("a", "deleted"))[0][1] == "gone:event-2"


@pytest.mark.parametrize("failure", [ConnectorError("down"), ItemDenied("denied")])
async def test_permissions_after_a_fetch_failure_record_the_revocation(
    engine_url: str, failure: Exception
) -> None:
    async with make_rig(engine_url) as other:
        other.add("a", b"one", "g")
        await other.sync()
        assert await other.sees("a")
        other.backend.change("a", b"two")
        other.backend.set_permissions("a", [other.principal("h")])  # a revocation of g
        other.connector.fail_fetch["a"] = failure
        await other.sync()
        assert not await other.sees("a", "g")
        # a failed revision holds no text, so the read is recorded as it is; a denied item is
        # seen by nobody (M12-100 decision 4 and amendment 1)
        denied = isinstance(failure, ItemDenied)
        wanted = ("error", []) if denied else ("known", [other.principal("h")])
        assert await other.current_evidence("a") == wanted
        assert await other.sees("a", "h") is not denied


async def test_the_replay_of_a_batch_changes_no_row(rig: Rig) -> None:
    rig.add("a")
    rig.add("b")
    rig.backend.failing.add("b")
    await rig.sync()
    before = [await count(rig, table) for table in TABLES]
    reads = len(rig.connector.permission_reads)
    await rewind(rig)
    await rig.sync()
    assert [await count(rig, table) for table in TABLES] == before
    assert len(rig.connector.permission_reads) == reads  # a replayed key reads nothing
    assert (await rig.runs())[-1][2] == {"replayed": 2}


# --- criterion 7: restart --------------------------------------------------------------------


async def test_a_run_that_stops_after_37_of_100_items_completes_without_duplicates(
    engine_url: str,
) -> None:
    async with (
        make_rig(engine_url, page_size=10) as rig,
        make_rig(engine_url, page_size=10) as ref,
    ):
        for index in range(100):
            rig.add(f"i{index:03}", f"content {index}".encode())
            ref.add(f"i{index:03}", f"content {index}".encode())
        await ref.sync()  # the uninterrupted run
        puts = 0
        real_put = rig.store.put

        async def dying_put(data: bytes, media_type: str) -> Any:
            nonlocal puts
            puts += 1
            if puts == 38:  # 37 items are done; three batches of ten are committed
                raise ContentStoreUnavailable
            return await real_put(data, media_type)

        rig.store.put = dying_put  # type: ignore[method-assign]
        with pytest.raises(ContentStoreUnavailable):
            await rig.sync()
        assert await rig.checkpoint() == "30"
        rig.store.put = real_put  # type: ignore[method-assign]
        await rig.sync()
        for run in (rig, ref):
            assert await run.rows(
                "SELECT count(*) FROM assets WHERE source_id = %s", run.source_id
            ) == [(100,)]
            assert await run.rows(
                "SELECT count(*) FROM asset_revisions r JOIN assets a ON a.id = r.asset_id "
                "WHERE a.source_id = %s",
                run.source_id,
            ) == [(100,)]
            assert await run.rows(
                "SELECT kind, count(*) FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
                "WHERE a.source_id = %s GROUP BY kind",
                run.source_id,
            ) == [("added", 100)]  # no ignored and no failed row
        assert await rig.checkpoint() == await ref.checkpoint() == "100"


# --- criterion 8: new version, rename, deletion, permission change ---------------------------


async def test_a_version_a_rename_a_deletion_and_a_permission_change_reach_the_catalog(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    first = await rig.asset("a")
    assert first[1] == "docs/a.txt"
    rig.backend.change("a", b"two")  # a new version: one more revision, current moves
    await rig.sync()
    second = await rig.asset("a")
    assert len(await rig.revisions("a")) == 2
    assert second[3] != first[3]
    rig.backend.rename("a", "docs/moved/a.txt")  # a rename: the path is updated, the id is kept
    await rig.sync()
    third = await rig.asset("a")
    assert third[1] == "docs/moved/a.txt"
    assert third[0] == first[0]
    rig.backend.set_permissions("a", [rig.principal("h")])  # new evidence, current moves
    rig.backend.change("a", b"three")
    await rig.sync()
    fourth = await rig.asset("a")
    assert fourth[4] not in (first[4], third[4])
    assert await rig.current_evidence("a") == ("known", [rig.principal("h")])
    assert not await rig.sees("a", "g")
    rig.backend.delete("a")  # a deletion sets deleted_at (D13)
    await rig.sync()
    assert (await rig.asset("a"))[2] is True
    assert [kind for kind, _ in await rig.changes("a")] == [
        "added",
        "changed",
        "renamed",
        "changed",
        "deleted",
    ]


# --- criterion 10 and amendments M02-8 13, M02-10 1: the size limit --------------------------


async def test_an_item_over_the_limit_is_skipped_with_its_reason_and_not_stored(
    engine_url: str,
) -> None:
    async with make_rig(engine_url, max_item_bytes=10) as small:
        small.add("big", b"x" * 11, "g")
        small.add("fit", b"y" * 10, "g")
        await small.sync()
        assert [r[1:] for r in await small.revisions("big")] == [("skipped", "max_item_bytes")]
        assert (await small.current_revision("fit"))[1] == "fetched"
        assert not await small.store.exists(hashlib.sha256(b"x" * 11).hexdigest())
        assert "big" in small.connector.permission_reads  # M02-8 7: still read
        assert (await small.runs())[0][2]["skipped"] == 1


async def test_the_source_the_engine_builds_carries_the_configured_limit(engine_url: str) -> None:
    async with make_rig(engine_url, max_item_bytes=1234) as small:
        async with await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as conn:
            row = await sources.get(conn, small.source_id)
        assert row is not None
        built = await source_for(Loaded(row, None), small.settings)
        assert built.limits.max_item_bytes == 1234
        assert built.connector_type == small.connector_type


async def test_an_oversized_item_through_get_is_skipped_not_failed(rig: Rig) -> None:
    """A connector's ``ItemTooLarge`` is the core's own after ``get()``; the engine catches it
    before ``ContractViolation``, which it subclasses (mutation: the other order is ``failed``)."""
    rig.add("a", b"content", "g")
    rig.connector.fail_fetch["a"] = ItemTooLarge(f"size {LEAK}")
    await rig.sync()
    assert [r[1:] for r in await rig.revisions("a")] == [("skipped", "max_item_bytes")]
    assert LEAK not in repr(await rig.rows("SELECT * FROM asset_revisions"))


async def test_a_contract_violation_from_fetch_is_failed_with_a_fixed_reason(rig: Rig) -> None:
    rig.add("a")
    rig.connector.fail_fetch["a"] = ContractViolation("forged")
    await rig.sync()
    assert [r[1:] for r in await rig.revisions("a")] == [("failed", "contract_violation")]


async def test_a_contract_violation_from_changes_fails_the_run_and_commits_nothing(
    rig: Rig,
) -> None:
    rig.add("a")
    rig.connector.fail_changes = ContractViolation("forged")
    with pytest.raises(ContractViolation):
        await rig.sync()
    assert await rig.checkpoint() is None
    assert [(r[1], r[2]) for r in await rig.runs()] == [
        ("failed", {"error_class": "ContractViolation"})
    ]


# --- amendments M02-8 4, M02-9 3, M02-10 11 --------------------------------------------------


async def test_a_collection_is_mapped_and_an_item_without_one_has_none(rig: Rig) -> None:
    rig.backend.collection("repo-1", "Repo One")
    rig.backend.add("a", "docs/a.txt", b"one", principals=[rig.principal("g")], collection="repo-1")
    rig.add("b")
    await rig.sync()
    rows = await rig.rows(
        "SELECT a.external_id, c.external_id FROM assets a LEFT JOIN collections c "
        "ON c.id = a.collection_id WHERE a.source_id = %s ORDER BY 1",
        rig.source_id,
    )
    assert rows == [("a", "repo-1"), ("b", None)]


async def test_a_media_type_with_parameters_is_stored_and_the_revision_is_fetched(
    rig: Rig,
) -> None:
    rig.connector.media_type = "text/plain; charset=utf-8"
    rig.add("a", b"one")
    await rig.sync()
    assert (await rig.current_revision("a"))[1] == "fetched"
    assert ("text/plain; charset=utf-8",) in await rig.rows(
        "SELECT media_type FROM content_objects"
    )


async def test_the_engine_calls_put_for_every_item_and_never_asks_exists(rig: Rig) -> None:
    calls: list[tuple[bytes, str]] = []
    real_put = rig.store.put

    async def spy_put(data: bytes, media_type: str) -> Any:
        calls.append((data, media_type))
        return await real_put(data, media_type)

    async def no_exists(content_hash: str) -> bool:
        raise AssertionError("the engine must not ask exists")

    rig.store.put = spy_put  # type: ignore[method-assign]
    rig.store.exists = no_exists  # type: ignore[method-assign]
    rig.connector.media_type = "text/markdown"
    rig.add("a", b"same")
    rig.add("b", b"same")  # the blob is stored by now: put is still called, with this media type
    await rig.sync()
    assert calls == [(b"same", "text/markdown"), (b"same", "text/markdown")]


async def test_a_store_error_is_whole_batch_and_there_is_no_store_error_reason(rig: Rig) -> None:
    """M02-9 2: every exception from ``put`` rolls the batch back; the reason is never used."""
    rig.add("a")
    rig.add("b")

    async def failing(data: bytes, media_type: str) -> Any:
        raise ValueError(LEAK)

    rig.store.put = failing  # type: ignore[method-assign]
    with pytest.raises(ValueError, match=LEAK):
        await rig.sync()
    assert await rig.checkpoint() is None
    assert await count(rig, "assets") == 0
    assert [(r[1], r[2]) for r in await rig.runs()] == [("failed", {"error_class": "ValueError"})]
    assert LEAK not in repr(await rig.runs())


async def test_a_disabled_source_is_not_synced_and_a_missing_one_fails(rig: Rig) -> None:
    await rig.rows("UPDATE sources SET enabled = false WHERE id = %s", rig.source_id)
    rig.add("a")
    await ingest.sync(rig.env, make_job("sync", rig.source_id))
    assert await rig.runs() == []
    assert rig.connector.checkpoints == []
    with pytest.raises(Exception, match="not in the catalog"):
        await ingest.sync(rig.env, make_job("sync", uuid4()))


async def test_a_job_that_names_no_source_is_invalid(rig: Rig) -> None:
    job = make_job("sync", rig.source_id)
    for payload in ({}, {"source_id": 5}, {"source_id": "not-a-uuid"}):
        broken = type(job)(**{**job.__dict__, "payload": payload})
        with pytest.raises(ValueError, match="no source"):
            await ingest.sync(rig.env, broken)


async def test_the_sync_never_touches_its_own_jobs_row(rig: Rig) -> None:
    """M02-11 1: no statement the handler sends mentions the queue's table."""
    seen: list[str] = []
    real = psycopg.AsyncConnection.execute

    async def spy(self: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(query.decode() if isinstance(query, bytes) else str(query))
        return await real(self, query, *args, **kwargs)

    rig.add("a")
    psycopg.AsyncConnection.execute = spy  # type: ignore[method-assign]
    try:
        await rig.sync()
    finally:
        psycopg.AsyncConnection.execute = real  # type: ignore[method-assign]
    assert len(seen) > 10
    assert [q for q in seen if " jobs" in q.lower()] == []
