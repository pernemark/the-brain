"""An item found gone by ``fetch``, restored, and found gone again under the same change key is
deleted again; a replay stays a no-op (M12-16, issue #270).

The connector lists one event more than once (its checkpoint is moved back) and ``fetch`` finds the
item gone. Real PostgreSQL, the real ``sync`` and ``reconcile`` handlers, the fake connector and
store. Synthetic data only.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Any

import pytest

from brain.core import text_policy
from brain.core.catalog import assets, known
from brain.core.connector_api import Change, ItemGone
from brain.testing.fake_connector import FakeEvent
from tests.core.coverage_support import check, states
from tests.core.engine_support import Rig

pytestmark = pytest.mark.anyio

TABLES = ("assets", "asset_changes", "asset_revisions", "permission_evidence", "coverage_items")


class Injected(Exception):
    pass


async def relist(rig: Rig, after: str | None = None) -> None:
    """Move the checkpoint back, so the next sync lists the events after it again."""
    await rig.rows(
        "UPDATE sync_checkpoints SET checkpoint = to_jsonb(%s::text) WHERE source_id = %s",
        after,
        rig.source_id,
    )


async def gone_sync(rig: Rig, ext: str = "p") -> None:
    """A sync during which ``fetch`` finds the item gone, though the source listed it."""
    rig.connector.fail_fetch[ext] = ItemGone("gone")
    try:
        await rig.sync()
    finally:
        del rig.connector.fail_fetch[ext]


async def restore(rig: Rig, ext: str = "p") -> None:
    """The source has the item again, without an event: a reconcile restores it."""
    await rig.reconcile()
    assert (await rig.asset(ext))[2] is False
    assert await rig.sees(ext)
    assert ext in await states(rig)


async def assert_removed(rig: Rig, ext: str = "p") -> None:
    assert (await rig.asset(ext))[2] is True
    assert not await rig.sees(ext)
    assert ext not in await states(rig)
    await check(rig)


async def contents(rig: Rig) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of the tables, as text."""
    return {
        table: await rig.rows(f"SELECT t::text FROM {table} t ORDER BY t::text") for table in TABLES
    }


async def deleted_keys(rig: Rig, ext: str = "p") -> list[str]:
    return [key for _, key in await rig.changes(ext, "deleted")]


async def test_gone_again_after_restore_is_deleted(rig: Rig) -> None:
    """Criterion 1. Mutation: the key is ``gone:<change_key>`` always."""
    rig.add("p", b"one", "g")
    await gone_sync(rig)
    await assert_removed(rig)
    await restore(rig)
    kind, restored = (await rig.changes("p"))[-1]
    assert kind == "restored"
    await relist(rig)
    await gone_sync(rig)  # the same event: it was never logged itself, so it is fetched again
    await assert_removed(rig)
    digest = hashlib.sha256(f'["event-1","{restored}"]'.encode("ascii")).hexdigest()
    assert await deleted_keys(rig) == ["gone:event-1", f"gone-again:{digest}"]


async def test_every_cycle_of_restore_and_deletion_deletes_under_a_key_of_its_own(rig: Rig) -> None:
    """Criterion 2. Mutation: leave the last logged key out of the digest (the third deletion
    finds the second's key)."""
    rig.add("p", b"one", "g")
    for cycle in range(1, 5):  # the first deletion, then the sequence three times
        await relist(rig)
        await gone_sync(rig)
        await assert_removed(rig)
        assert len(set(await deleted_keys(rig))) == cycle
        await restore(rig)


async def test_a_replay_of_the_second_deletion_changes_no_row(rig: Rig) -> None:
    """Criterion 3. Mutation: drop the live check (the replay logs a new key as ``ignored``)."""
    rig.add("p", b"one", "g")
    await gone_sync(rig)
    await restore(rig)
    await relist(rig)
    await gone_sync(rig)
    before = await contents(rig)
    for _ in range(2):
        await relist(rig)
        await gone_sync(rig)
        assert rig.connector.fetched[-1] == "p"  # the replay reached the source
        assert await contents(rig) == before


async def test_a_gone_key_logged_as_ignored_deletes_after_a_restore(rig: Rig) -> None:
    """Criterion 4: the second event's own ``gone:`` key was logged while the item was deleted."""
    rig.add("p", b"one", "g")
    rig.backend.change("p", b"two")
    await gone_sync(rig)
    assert await rig.changes("p") == [("deleted", "gone:event-1"), ("ignored", "gone:event-2")]
    await restore(rig)
    await relist(rig, after="1")  # only the second event is listed again
    await gone_sync(rig)
    await assert_removed(rig)
    assert (await deleted_keys(rig))[-1].startswith("gone-again:")


async def test_the_second_deletion_of_keys_at_the_bound_is_stored(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 7: the change key and the asset's last logged key are of the largest size each."""
    at_bound = {
        seq: str(seq) + "a" * 3 + "\U0001d11e" * ((text_policy.MAX_KEY_BYTES - 4) // 4)
        for seq in (1, 2)
    }
    assert {len(key.encode()) for key in at_bound.values()} == {text_policy.MAX_KEY_BYTES}
    real = rig.connector.change_of

    def change_of(event: FakeEvent) -> Change:
        return replace(real(event), change_key=at_bound[event.seq])

    monkeypatch.setattr(rig.connector, "change_of", change_of)
    rig.add("p", b"one", "g")
    await gone_sync(rig)
    await restore(rig)
    rig.backend.change("p", b"two")
    await rig.sync()
    assert (await rig.changes("p"))[-1] == ("changed", at_bound[2])
    await relist(rig)
    await gone_sync(rig)
    await assert_removed(rig)
    assert (await deleted_keys(rig))[-1].startswith("gone-again:")


@pytest.mark.parametrize("where", ["the deletion", "the read of the last key"])
async def test_a_failing_second_deletion_writes_error_evidence_for_the_item(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Criterion 8: the batch rolls back with its checkpoint and the item is hidden."""
    rig.add("p", b"one", "g")
    await gone_sync(rig)
    await restore(rig)
    await relist(rig)

    async def failing(*args: Any) -> Any:
        raise Injected

    with monkeypatch.context() as patched:
        if where == "the deletion":
            patched.setattr(assets, "apply_change", failing)
        else:
            patched.setattr(known, "lookup", failing)
        with pytest.raises(Injected):
            await gone_sync(rig)
    assert await rig.checkpoint() is None
    assert await rig.current_evidence("p") == ("error", [])
    assert not await rig.sees("p")
    assert len(await deleted_keys(rig)) == 1
    await gone_sync(rig)  # the retry deletes it
    await assert_removed(rig)
