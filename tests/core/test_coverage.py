"""The coverage inventory on real PostgreSQL with the fake connector and store (M02-6 criteria 2
and 4 to 8 and the amendments M01-9 1 to 5, M02-8 1 to 4, M02-10 1, M02-11 2).

The recorder alone is in ``tests/core/catalog/test_coverage_recorder.py``, the pure rules in
``test_coverage_policy.py``, the races and retries in ``test_coverage_races.py`` and the property
test in ``test_coverage_property.py``. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from brain.core import coverage
from brain.core.catalog import assets, checkpoints, evidence, failures, revisions
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.revisions import RevisionInput
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    ContractViolation,
    DiscoveredItem,
    Discovery,
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionUnknown,
)
from brain.core.content_store import ContentStoreUnavailable
from brain.core.coverage_policy import Step
from brain.testing.fake_connector import revision_of
from tests.core.coverage_support import SIX, check, state_of, states, totals, view
from tests.core.engine_support import Rig, make_rig, reconcile_between

pytestmark = pytest.mark.anyio

LEAK = "LEAK-CANARY-77c3"
INDEXED = ("indexed", None)


class OwnError(ConnectorError):
    pass


async def count(rig: Rig, table: str) -> int:
    return int((await rig.rows(f"SELECT count(*) FROM {table}"))[0][0])


async def coverage_rows(rig: Rig) -> int:
    return await count(rig, "coverage_items")


async def poison(rig: Rig, ext: str, content: bytes) -> None:
    """Store a revision under the source revision ``content`` will have with another hash: the
    sync's revision for it raises ``RevisionConflict`` (a real one, no patching)."""
    asset_id = (await rig.asset(ext))[0]
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        await revisions.record(
            conn, asset_id, RevisionInput(revision_of(content), content_hash="0" * 64)
        )


# --- criterion 2: what each state means ------------------------------------------------------


async def test_a_fetched_item_is_indexed_in_its_collection_and_discovered_never_rests(
    rig: Rig,
) -> None:
    rig.backend.collection("repo", "Repo")
    rig.backend.add("a", "docs/a.txt", b"one", principals=[rig.principal("g")], collection="repo")
    await rig.sync()
    assert await states(rig) == {"a": INDEXED}
    assert await view(rig) == {"repo": (0, 1, 0, 0, 0, 0, 1)}
    # the engine writes discovered and fetched in one savepoint: nothing rests as discovered
    assert (await check(rig))["discovered"] == 0
    row = await rig.one(
        "SELECT k.external_id FROM coverage_items c JOIN collections k ON k.id = c.collection_id"
    )
    assert row == "repo"


async def test_a_denied_item_is_denied_with_the_reason_denied(rig: Rig) -> None:
    rig.add("a")
    rig.connector.fail_fetch["a"] = ItemDenied(f"denied {LEAK}")
    await rig.sync()
    assert await states(rig) == {"a": ("denied", "denied")}
    await check(rig)


async def test_a_failing_item_is_failed_with_the_error_class_never_the_text(rig: Rig) -> None:
    rig.add("a")
    rig.add("b")
    rig.connector.fail_fetch["a"] = OwnError(f"{LEAK} /secret/path principal x")
    rig.connector.fail_fetch["b"] = ContractViolation("forged")
    await rig.sync()
    assert await states(rig) == {
        "a": ("failed", "OwnError"),
        "b": ("failed", "contract_violation"),
    }
    assert LEAK not in repr(await rig.rows("SELECT * FROM coverage_items"))
    await check(rig)


async def test_an_oversized_item_is_skipped_with_the_rule_and_a_too_large_error_is_not_failed(
    engine_url: str,
) -> None:
    async with make_rig(engine_url, max_item_bytes=10) as small:
        small.add("big", b"x" * 11, "g")
        small.add("fit", b"y" * 10, "g")
        small.add("raised", b"z", "g")
        small.connector.fail_fetch["raised"] = ItemTooLarge(f"size {LEAK}")
        await small.sync()
        assert await states(small) == {
            "big": ("skipped", "max_item_bytes"),
            "fit": INDEXED,
            "raised": ("skipped", "max_item_bytes"),
        }
        await check(small)


async def test_an_item_discover_reports_skipped_is_skipped_with_discovers_reason(rig: Rig) -> None:
    rig.add("with", b"big")
    rig.add("without", b"big2")
    rig.backend.skipped["with"] = "too_big"
    rig.backend.skipped["without"] = "unsupported_type"
    rig.connector.without_revision.add("without")  # M02-8 amendment 4: no source revision
    await rig.reconcile()
    assert await states(rig) == {
        "with": ("skipped", "too_big"),
        "without": ("skipped", "unsupported_type"),
    }
    assert await rig.revisions("without") == []  # no revision row, and still counted skipped
    assert (await check(rig))["skipped"] == 2
    await rig.reconcile()  # nothing moves on the next run
    assert await states(rig) == {
        "with": ("skipped", "too_big"),
        "without": ("skipped", "unsupported_type"),
    }


async def test_a_new_version_a_rename_and_a_recovery_keep_exactly_one_state(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    rig.connector.fail_fetch["b"] = ConnectorError("down")
    await rig.sync()
    assert await states(rig) == {"a": INDEXED, "b": ("failed", "ConnectorError")}
    rig.backend.change("a", b"three")
    rig.backend.rename("a", "docs/renamed.txt")
    del rig.connector.fail_fetch["b"]
    rig.backend.change("b", b"four")  # a later event: b recovers
    await rig.sync()
    assert await states(rig) == {"a": INDEXED, "b": INDEXED}
    assert (await check(rig))["total"] == 2


async def test_a_denied_item_recovers_at_the_same_revision_once_the_source_allows_it(
    rig: Rig,
) -> None:
    """Each reconcile fetches a denied item again (``docs/work/M12-26.md``)."""
    rig.add("a", b"one", "g")
    rig.backend.denied.add("a")
    await rig.sync()
    await rig.reconcile()
    assert await state_of(rig, "a") == ("denied", "denied")
    rig.backend.denied.discard("a")
    await rig.reconcile()
    assert await state_of(rig, "a") == INDEXED


async def test_a_skipped_item_stays_skipped_after_the_limit_is_raised_until_it_changes(
    engine_url: str,
) -> None:
    async with make_rig(engine_url, max_item_bytes=10) as small:
        small.add("big", b"x" * 11, "g")
        await small.sync()
        assert await state_of(small, "big") == ("skipped", "max_item_bytes")
        await small.reconcile()
        assert await state_of(small, "big") == ("skipped", "max_item_bytes")  # same revision
        small.backend.change("big", b"y" * 5)
        await small.reconcile()
        assert await state_of(small, "big") == INDEXED


# --- stale: a source that reports a newer revision it cannot yet serve ----------------------


async def test_a_fetch_of_a_revision_already_held_while_the_source_reports_a_newer_is_stale(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.connector.lagging["a"] = b"one"  # the source's fetch lags its change feed
    rig.backend.change("a", b"two")
    await rig.sync()
    assert await states(rig) == {"a": ("stale", "newer_revision")}
    assert await rig.current_revision("a") == (revision_of(b"one"), "fetched")  # nothing newer held
    await check(rig)
    await rig.reconcile()  # reconcile does not confirm the stored revision: still stale
    assert await states(rig) == {"a": ("stale", "newer_revision")}
    del rig.connector.lagging["a"]  # the source catches up
    await rig.reconcile()
    assert await states(rig) == {"a": INDEXED}
    assert await rig.current_revision("a") == (revision_of(b"two"), "fetched")


async def test_a_fetch_newer_than_the_reported_revision_and_not_held_before_is_indexed(
    rig: Rig,
) -> None:
    """The source reports r2 but serves r3, which was never stored: ahead, not behind.
    Mutation: drop the ``is_fetched`` condition of the lag rule (then it is stale)."""
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.change("a", b"two")

    async def move_on(ext: str) -> None:  # the source has r3 by the time it is fetched
        rig.connector.hooks.clear()
        rig.backend.change("a", b"three")

    rig.connector.hooks["fetch"] = move_on
    await rig.sync()
    assert await states(rig) == {"a": INDEXED}
    assert await rig.current_revision("a") == (revision_of(b"three"), "fetched")
    await check(rig)


async def test_a_new_version_whose_fetch_is_not_held_before_is_indexed_not_stale(rig: Rig) -> None:
    """An added event and a changed event in one batch: the first event's revision is older than
    what the fetch returns, and what the fetch returns was not held before: indexed."""
    rig.add("a", b"one", "g")
    rig.backend.change("a", b"two")
    await rig.sync()
    assert await states(rig) == {"a": INDEXED}
    assert (await rig.runs())[-1][2].get("failed") is None


# --- deletion, tombstones, ignored changes, restore (amendments M01-9 1 and 2) ----------------


async def test_a_deleted_item_leaves_the_counts_and_a_restored_one_is_indexed_again(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    await rig.sync()
    rig.backend.delete("a")
    await rig.sync()
    assert await states(rig) == {"b": INDEXED}
    assert (await check(rig))["total"] == 1
    rig.add("a", b"three", "g")  # re-created: reported as added, which restores
    await rig.sync()
    assert [kind for kind, _ in await rig.changes("a")] == ["added", "deleted", "restored"]
    assert await states(rig) == {"a": INDEXED, "b": INDEXED}
    assert (await check(rig))["total"] == 2


async def test_a_tombstone_has_no_row_and_is_in_no_count_and_restore_gives_it_one(
    rig: Rig,
) -> None:
    rig.add("t", b"one", "g")
    rig.backend.delete("t")  # gone before the sync fetched the added event
    await rig.sync()
    assert (await rig.asset("t"))[2] is True
    assert await states(rig) == {}
    assert await view(rig) == {}
    await check(rig)
    rig.add("t", b"two", "g")
    await rig.sync()
    assert await states(rig) == {"t": INDEXED}
    assert [kind for kind, _ in await rig.changes("t")][-1] == "restored"


async def test_a_deletion_of_an_asset_without_a_row_is_a_no_op(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    await rig.rows("DELETE FROM coverage_items WHERE source_id = %s", rig.source_id)
    rig.backend.delete("a")
    await rig.sync()  # the deleted event finds no row: nothing to remove, nothing raised
    assert (await rig.asset("a"))[2] is True
    assert await states(rig) == {}


async def test_an_ignored_change_causes_no_transition(rig: Rig) -> None:
    """A change for a deleted asset whose fetch succeeds is logged ``ignored``: no row appears."""
    rig.add("a", b"one", "g")
    ref = rig.backend.items["a"]
    revision = revision_of(ref.content)

    async def crafted(source: Any, checkpoint: Any) -> ChangeBatch:
        return ChangeBatch(
            [
                Change("added", "a", "k1", "docs/a.txt", revision),
                Change("deleted", "a", "k2"),
                Change("changed", "a", "k3", "docs/a.txt", revision),
            ],
            Checkpoint("3"),
            True,
        )

    rig.connector.changes = crafted  # type: ignore[method-assign]
    await rig.sync()
    assert [kind for kind, _ in await rig.changes("a")] == ["added", "deleted", "ignored"]
    assert (await rig.asset("a"))[2] is True
    assert await states(rig) == {}  # k1's row went with k2, and the ignored k3 gave none back
    await check(rig)


# --- criterion 5: exactness -------------------------------------------------------------------


async def test_a_scripted_run_of_fifty_items_gives_exactly_the_specified_counts(
    engine_url: str,
) -> None:
    async with make_rig(engine_url, max_item_bytes=100) as rig:
        for key in ("c1", "c2", "c3"):
            rig.backend.collection(key, key)
        collections = ["c1", "c2", "c3", None]

        def add(ext: str, number: int, content: bytes) -> None:
            rig.backend.add(
                ext,
                f"docs/{ext}.txt",
                content,
                principals=[rig.principal("g")],
                collection=collections[number % 4],
            )

        groups = {
            "ok": 30,
            "den": 5,
            "fail": 3,
            "big": 2,
            "stale": 4,
            "gone": 6,
        }
        number = 0
        for group, size in groups.items():
            for index in range(size):
                content = b"x" * 150 if group == "big" else f"{group} {index} v1".encode()
                add(f"{group}{index}", number, content)
                number += 1
        assert number == 50
        for index in range(5):
            rig.backend.denied.add(f"den{index}")
        for index in range(3):
            rig.backend.failing.add(f"fail{index}")
        await rig.sync()
        for index in range(6):
            rig.backend.delete(f"gone{index}")  # six further items deleted
        await rig.sync()
        for index in range(4):  # four seen with a newer revision, not yet fetched
            rig.connector.lagging[f"stale{index}"] = f"stale {index} v1".encode()
            rig.backend.change(f"stale{index}", f"stale {index} v2".encode())
        await rig.sync()

        found = await check(rig)
        assert found == {
            "indexed": 30,
            "denied": 5,
            "failed": 3,
            "skipped": 2,
            "stale": 4,
            "discovered": 0,
            "total": 44,
        }
        now = await states(rig)
        assert {name: sum(1 for s, _ in now.values() if s == name) for name in SIX} == {
            "discovered": 0,
            "indexed": 30,
            "stale": 4,
            "denied": 5,
            "skipped": 2,
            "failed": 3,
        }
        assert {r for s, r in now.values() if s == "denied"} == {"denied"}
        assert {r for s, r in now.values() if s == "failed"} == {"ConnectorError"}
        assert {r for s, r in now.values() if s == "skipped"} == {"max_item_bytes"}
        assert {r for s, r in now.values() if s == "stale"} == {"newer_revision"}
        # per collection (and the group without one), the six counts sum to its total
        per = await view(rig)
        assert set(per) == {"c1", "c2", "c3", None}
        assert all(sum(column[:6]) == column[6] for column in per.values())
        assert sum(column[6] for column in per.values()) == 44
        assert not any(ext.startswith("gone") for ext in now)  # deleted: in no state
        again = await rig.one("SELECT count(*) FROM coverage_items")
        assert again == 44
        # the operator query gives the same numbers
        async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
            listed = await coverage.counts(conn, rig.source_id)
        assert sum(c.total for c in listed) == 44
        assert sum(c.states_sum for c in listed) == 44
        assert sum(c.indexed for c in listed) == 30
        # a reconcile in the same situation changes none of it
        await rig.reconcile()
        assert await totals(rig) == found
        del rig.connector.lagging["stale0"], rig.connector.lagging["stale1"]
        await rig.reconcile()  # two of the four are confirmed now
        later = await check(rig)
        assert (later["indexed"], later["stale"], later["total"]) == (32, 2, 44)


# --- criterion 6: a restart in the middle of the run -----------------------------------------


async def test_a_restart_in_the_middle_of_the_run_leaves_the_counts_of_an_uninterrupted_run(
    engine_url: str,
) -> None:
    async with (
        make_rig(engine_url, page_size=10, max_item_bytes=100) as rig,
        make_rig(engine_url, page_size=10, max_item_bytes=100) as ref,
    ):
        for run in (rig, ref):
            run.backend.collection("c1", "c1")
            for index in range(100):
                content = b"x" * 150 if index % 19 == 0 else f"content {index}".encode()
                run.backend.add(
                    f"i{index:03}",
                    f"docs/i{index:03}.txt",
                    content,
                    principals=[run.principal("g")],
                    collection="c1" if index % 2 else None,
                )
            run.backend.denied.update(f"i{index:03}" for index in range(3, 100, 11))
            run.backend.failing.update(f"i{index:03}" for index in range(5, 100, 13))
        await ref.sync()  # the uninterrupted run
        puts = 0
        real_put = rig.store.put

        async def dying_put(data: bytes, media_type: str) -> Any:
            nonlocal puts
            puts += 1
            if puts == 38:
                raise ContentStoreUnavailable
            return await real_put(data, media_type)

        rig.store.put = dying_put  # type: ignore[method-assign]
        with pytest.raises(ContentStoreUnavailable):
            await rig.sync()
        half = await check(rig)  # the committed batches are consistent on their own
        assert 0 < half["total"] < 100
        assert int(await rig.checkpoint() or 0) < 100
        rig.store.put = real_put  # type: ignore[method-assign]
        await rig.sync()
        assert await states(rig) == await states(ref)
        assert await check(rig) == await check(ref)
        assert await view(rig) == await view(ref)
        assert (await check(rig))["total"] == 100
        assert await rig.checkpoint() == await ref.checkpoint() == "100"


# --- criterion 7: in the transaction of the catalog change -----------------------------------


async def test_a_failure_after_the_catalog_write_and_before_commit_leaves_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    for ext in ("a", "b", "c"):
        rig.add(ext, f"content {ext}".encode(), "g")
    rig.backend.denied.add("b")

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("injected before commit")  # after every item's catalog write

    monkeypatch.setattr(checkpoints, "save", boom)
    with pytest.raises(RuntimeError, match="injected before commit"):
        await rig.sync()
    assert await count(rig, "assets") == 0  # no catalog change
    assert await coverage_rows(rig) == 0  # no coverage change
    assert await rig.checkpoint() is None  # no checkpoint move
    monkeypatch.undo()
    await rig.sync()
    assert await states(rig) == {"a": INDEXED, "b": ("denied", "denied"), "c": INDEXED}


async def test_a_failing_batch_takes_only_its_own_coverage_with_it(
    engine_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with make_rig(engine_url, page_size=2) as paged:
        for index in range(4):
            paged.add(f"i{index}", f"content {index}".encode(), "g")
        real = coverage.record
        calls = 0

        async def third_fails(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 3:  # the first item of the second batch
                raise RuntimeError("injected in the recorder")
            return await real(*args, **kwargs)

        monkeypatch.setattr(coverage, "record", third_fails)
        with pytest.raises(RuntimeError, match="injected in the recorder"):
            await paged.sync()
        assert await paged.checkpoint() == "2"  # the first batch committed
        assert set(await states(paged)) == {"i0", "i1"}
        assert await count(paged, "assets") == 2
        await check(paged)
        monkeypatch.undo()
        await paged.sync()
        assert (await check(paged))["total"] == 4


async def test_a_failure_in_a_reconcile_write_leaves_neither_catalog_nor_coverage(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    real = coverage.record
    calls = 0

    async def second_fails(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected in the recorder")
        return await real(*args, **kwargs)

    monkeypatch.setattr(coverage, "record", second_fails)
    with pytest.raises(RuntimeError, match="injected in the recorder"):
        await rig.reconcile()
    assert await count(rig, "assets") == 0
    assert await coverage_rows(rig) == 0


async def holds_the_source_lock(rig: Rig) -> bool:
    """Whether another connection cannot take the source's ``sync_checkpoints`` row lock now."""
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as other:
        try:
            cursor = await other.execute(
                "SELECT 1 FROM sync_checkpoints WHERE source_id = %s FOR UPDATE NOWAIT",
                (rig.source_id,),
            )
        except psycopg.errors.LockNotAvailable:
            return True
        assert await cursor.fetchone() is not None, "the checkpoint row is not committed"
    return False


@pytest.mark.parametrize("run", ["sync", "reconcile"])
async def test_every_transition_is_written_while_the_source_lock_is_held(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, run: str
) -> None:
    """Amendment M02-11 2: the recorder writes in a transaction that already holds the source's
    ``sync_checkpoints`` row lock (and in no autocommit statement)."""
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    rig.backend.denied.add("b")
    await rig.rows(  # the row exists (and means "no checkpoint"), so another connection sees it
        "INSERT INTO sync_checkpoints (source_id, updated_at) VALUES (%s, now())", rig.source_id
    )
    if run == "reconcile":
        await rig.sync()
        rig.backend.change("a", b"three")
        rig.backend.delete("b")
    real = coverage.record
    seen: list[bool] = []

    async def spy(conn: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(await holds_the_source_lock(rig))
        return await real(conn, *args, **kwargs)

    monkeypatch.setattr(coverage, "record", spy)
    await (rig.sync() if run == "sync" else rig.reconcile())
    assert seen
    assert all(seen), "coverage was written without the source's checkpoint lock"


async def test_the_recorder_refuses_to_write_outside_a_transaction_in_the_engines_path(
    rig: Rig,
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    asset_id = (await rig.asset("a"))[0]
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        with pytest.raises(coverage.CoverageError):
            await coverage.record(conn, asset_id, [Step("failed", "Boom")], rig.clock())
    assert await states(rig) == {"a": INDEXED}


# --- amendments M01-9 3 and 4, M02-8 2 and 3: failed items -----------------------------------


async def test_a_revision_conflict_on_an_indexed_asset_is_failed_with_the_reason_code(
    rig: Rig,
) -> None:
    rig.backend.collection("repo-1", "Repo One")
    rig.backend.add("a", "docs/a.txt", b"one", principals=[rig.principal("g")], collection="repo-1")
    rig.add("b", b"two", "g")
    await rig.sync()
    assert await state_of(rig, "a") == INDEXED
    rig.backend.change("a", b"three")
    await poison(rig, "a", b"three")
    rig.backend.add("c", "docs/c.txt", b"four", principals=[rig.principal("g")])
    await rig.sync()
    assert await state_of(rig, "a") == ("failed", "RevisionConflict")
    assert (
        await rig.one(
            "SELECT k.external_id FROM coverage_items c JOIN assets a ON a.id = c.asset_id "
            "JOIN collections k ON k.id = c.collection_id WHERE a.external_id = 'a'"
        )
        == "repo-1"
    )
    assert await state_of(rig, "c") == INDEXED  # the batch went on
    found = await check(rig)
    assert (found["failed"], found["indexed"], found["total"]) == (1, 2, 3)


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
    real = assets.apply_change

    async def raising(conn: Any, change: Any) -> Any:
        if change.external_id == "bad" and change.kind != "deleted":
            raise InvalidInput("injected")
        return await real(conn, change)

    monkeypatch.setattr(assets, "apply_change", raising)
    await rig.sync()
    assert await states(rig) == {"bad": ("failed", "InvalidInput"), "ok": INDEXED}
    assert (
        await rig.one(
            "SELECT k.external_id FROM coverage_items c JOIN assets a ON a.id = c.asset_id "
            "JOIN collections k ON k.id = c.collection_id WHERE a.external_id = 'bad'"
        )
        == "repo-1"
    )
    found = await check(rig)
    assert (found["failed"], found["indexed"], found["total"]) == (1, 1, 2)


async def test_a_failure_record_for_an_item_never_seen_is_counted_once_as_failed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("bad", b"x", "g")
    real = assets.apply_change

    async def raising(conn: Any, change: Any) -> Any:
        if change.kind != "deleted":
            raise InvalidInput("injected")
        return await real(conn, change)

    monkeypatch.setattr(assets, "apply_change", raising)
    await rig.sync()
    assert await rig.current_revision("bad") == (revision_of(b"x"), "failed")
    assert await states(rig) == {"bad": ("failed", "InvalidInput")}
    assert (await check(rig))["total"] == 1


async def test_an_observation_on_a_fetched_revision_is_not_downgraded_but_coverage_follows_it(
    rig: Rig,
) -> None:
    """Amendment M01-9 4: the revision stays fetched (reason null); coverage takes the state and
    the reason code of the observation. A rename whose ``fetch`` failed writes nothing of the new
    path and leaves the item ``stale`` (``docs/work/M12-100.md`` amendment, point 7)."""
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.set_permissions("a", [rig.principal("g")])
    rig.backend.change("a", b"one")  # an event at the same revision and path
    rig.connector.fail_fetch["a"] = OwnError(f"{LEAK}")
    await rig.sync()
    assert await rig.revisions("a") == [(revision_of(b"one"), "fetched", None)]  # not downgraded
    assert await state_of(rig, "a") == ("failed", "OwnError")
    await check(rig)
    rig.backend.rename("a", "docs/moved.txt")  # a rename event: the same source revision
    await rig.sync()
    assert await rig.revisions("a") == [(revision_of(b"one"), "fetched", None)]
    assert await state_of(rig, "a") == ("stale", "newer_revision")
    await check(rig)


async def test_evidence_that_is_not_current_or_unknown_does_not_change_coverage(rig: Rig) -> None:
    """Amendment M01-9 5: permission freshness is decided in ``brain.permissions``, not here."""
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    await rig.sync()
    rig.backend.change("a", b"three")
    rig.connector.fail_permissions["a"] = PermissionUnknown("unreadable")
    rig.backend.set_permissions("b", [rig.principal("h")])
    rig.connector.read_at["b"] = rig.clock() - timedelta(hours=2)
    rig.backend.change("b", b"four")
    await rig.sync()
    assert (await rig.runs())[-1][2]["evidence_not_current"] == 1
    assert await states(rig) == {"a": INDEXED, "b": INDEXED}
    assert not await rig.sees("a")


# --- rolled-back batches leave no coverage change (amendment M01-9 3) -------------------------


async def test_a_deletion_that_raises_rolls_the_batch_back_with_its_coverage(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("y", b"one", "g")
    await rig.sync()
    before = await states(rig)
    rig.backend.delete("y")
    rig.add("n", b"new", "g")
    real = assets.apply_change

    async def failing(conn: Any, change: Any) -> Any:
        if change.external_id == "y" and change.kind == "deleted":
            raise RuntimeError(LEAK)
        return await real(conn, change)

    monkeypatch.setattr(assets, "apply_change", failing)
    with pytest.raises(RuntimeError, match="LEAK"):
        await rig.sync()
    assert await states(rig) == before  # y still has its row, n has none
    assert await rig.checkpoint() == "1"
    await check(rig)


async def test_an_item_gone_whose_deletion_raises_rolls_the_batch_back_with_its_coverage(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("y", b"one", "g")
    await rig.sync()
    before = await states(rig)
    rig.backend.change("y", b"two")
    rig.connector.fail_fetch["y"] = ItemGone("gone")
    real = assets.apply_change

    async def failing(conn: Any, change: Any) -> Any:
        if change.kind == "deleted":
            raise RuntimeError(LEAK)
        return await real(conn, change)

    monkeypatch.setattr(assets, "apply_change", failing)
    with pytest.raises(RuntimeError, match="LEAK"):
        await rig.sync()
    assert await states(rig) == before
    await check(rig)


async def test_a_failure_record_that_raises_rolls_the_batch_back_with_its_coverage(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("x", b"one", "g")
    await rig.sync()
    before = await states(rig)
    rig.backend.change("x", b"two")
    rig.add("z", b"new", "g")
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
        await rig.sync()
    assert await states(rig) == before
    await check(rig)


async def test_a_restore_whose_evidence_fails_stays_deleted_with_no_coverage_row(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.delete("a")
    await rig.sync()
    rig.add("a", b"two", "g")
    real = evidence.record

    async def failing(conn: Any, *args: Any, **kwargs: Any) -> Any:
        raise InvalidInput("injected")

    monkeypatch.setattr(evidence, "record", failing)
    await rig.sync()
    monkeypatch.setattr(evidence, "record", real)
    assert (await rig.asset("a"))[2] is True  # still deleted
    assert await states(rig) == {}
    await check(rig)


# --- amendment M02-8 1 and M02-10 1: collections ----------------------------------------------


async def test_assets_with_and_without_a_collection_are_counted_in_their_own_groups(
    rig: Rig,
) -> None:
    rig.backend.collection("k1", "K1")
    rig.backend.add("a", "docs/a.txt", b"1", principals=[rig.principal("g")], collection="k1")
    rig.backend.add("b", "docs/b.txt", b"2", principals=[rig.principal("g")])
    rig.backend.add("c", "docs/c.txt", b"3", principals=[rig.principal("g")])
    rig.backend.failing.add("c")
    await rig.sync()
    assert await view(rig) == {"k1": (0, 1, 0, 0, 0, 0, 1), None: (0, 1, 0, 0, 0, 1, 2)}
    assert (await check(rig))["total"] == 3
    await rig.reconcile()
    assert (await check(rig))["total"] == 3


async def test_a_collection_discover_does_not_list_keeps_its_assets_counted_there(
    rig: Rig,
) -> None:
    """Amendment M02-10 1: no run-time code compares ``changes`` and ``discover`` collections.
    The fake is scripted so: its ``discover`` lists no collection and gives the item none."""
    rig.backend.add("a", "docs/a.txt", b"1", principals=[rig.principal("g")], collection="K")
    rig.add("b", b"2", "g")
    await rig.sync()  # the change names K
    expected = {"K": (0, 1, 0, 0, 0, 0, 1), None: (0, 1, 0, 0, 0, 0, 1)}
    assert await view(rig) == expected

    async def unlisted(source: Any) -> Discovery:
        items = [
            DiscoveredItem(ItemRef(ext, held.path, revision_of(held.content)), None, "available")
            for ext, held in rig.backend.items.items()
            if not held.deleted
        ]
        return Discovery([], items)

    rig.connector.discover = unlisted  # type: ignore[method-assign]
    rig.backend.change("a", b"3")  # reconcile re-ingests a: it must stay under K
    await rig.reconcile()
    assert await view(rig) == expected
    assert (await check(rig))["total"] == 2


# --- amendment M02-11 2: concurrent runs of one source ----------------------------------------


async def test_two_concurrent_syncs_of_one_source_leave_the_counts_of_one_run(
    engine_url: str,
) -> None:
    async with (
        make_rig(engine_url, page_size=4) as rig,
        make_rig(engine_url, page_size=4) as ref,
    ):
        for run in (rig, ref):
            for index in range(12):
                run.add(f"i{index:02}", f"content {index}".encode(), "g")
            run.backend.denied.update({"i03", "i07"})
            run.backend.failing.add("i09")
        await ref.sync()
        await asyncio.gather(rig.sync("sync:one"), rig.sync("sync:two"))
        assert await states(rig) == await states(ref)
        assert await check(rig) == await check(ref)
        assert (await rig.runs())[0][1] == (await rig.runs())[1][1] == "succeeded"


async def test_a_sync_and_a_reconcile_running_together_leave_the_counts_of_one_run(
    engine_url: str,
) -> None:
    async with (
        make_rig(engine_url, page_size=4) as rig,
        make_rig(engine_url, page_size=4) as ref,
    ):
        for run in (rig, ref):
            for index in range(12):
                run.add(f"i{index:02}", f"content {index}".encode(), "g")
            run.backend.denied.add("i03")
            run.backend.failing.add("i09")
        await ref.sync()
        await asyncio.gather(rig.sync(), rig.reconcile())
        assert await states(rig) == await states(ref)
        assert await check(rig) == await check(ref)


async def test_reconcile_does_not_write_coverage_for_an_item_a_sync_changed(
    rig: Rig,
) -> None:
    """A changed item gets no coverage write from reconcile (``skipped_concurrent``)."""
    rig.add("x", b"one", "g")
    rig.connector.fail_fetch["x"] = ConnectorError("down")
    await rig.sync()
    assert await state_of(rig, "x") == ("failed", "ConnectorError")
    del rig.connector.fail_fetch["x"]

    async def between() -> None:
        rig.backend.change("x", b"two")
        rig.backend.denied.add("x")  # the sync commits r2 as denied
        await rig.sync()

    await reconcile_between(rig, "permissions_read", between)
    reconciled = [run for run in await rig.runs() if run[0] == "reconcile"][-1]
    assert reconciled[2]["skipped_concurrent"] == 1
    assert await state_of(rig, "x") == ("denied", "denied")  # the sync's, not reconcile's r1
    await check(rig)
