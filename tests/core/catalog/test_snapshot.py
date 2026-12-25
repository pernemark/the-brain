"""``catalog.snapshot`` (M02-5 amendment M02-11 10 a to c): the one-statement snapshot of a
source, the by-external-id lock and the comparison that decides what reconcile may write."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import assets, failures, snapshot, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.catalog.snapshot import AssetState, SeenTo, changed, lock_asset, source_state
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import sha

pytestmark = pytest.mark.anyio


def fetched(revision: str) -> RevisionInput:
    return RevisionInput(revision, content_hash=sha(revision))


async def add(aconn: AConn, source_id: UUID, ext: str, key: str = "k1", *, rev: str = "r1") -> UUID:
    applied = await assets.apply_change(
        aconn,
        Change(source_id, ext, "added", key, path=f"docs/{ext}.md", revision=fetched(rev)),
    )
    assert applied.asset_id is not None
    return applied.asset_id


class CountingConnection:
    def __init__(self, conn: AConn) -> None:
        self._conn = conn
        self.statements = 0

    async def execute(self, query: Any, params: Any = None) -> Any:
        self.statements += 1
        return await self._conn.execute(query, params)


async def test_the_snapshot_is_one_statement_and_holds_the_live_assets_of_the_source(
    aconn: AConn, source_id: UUID
) -> None:
    live = await add(aconn, source_id, "live")
    await add(aconn, source_id, "gone")
    await assets.apply_change(aconn, Change(source_id, "gone", "deleted", "k2"))
    await assets.apply_change(aconn, Change(source_id, "tomb", "deleted", "k1"))  # a tombstone
    failed = await failures.record_failed(
        aconn, source_id, "bad", "k1", path="docs/bad.md", reason="X", source_revision="rb"
    )
    spy = CountingConnection(aconn)
    state = await source_state(spy, source_id)  # type: ignore[arg-type]
    assert spy.statements == 1  # one statement: one snapshot
    assert set(state) == {"live", "bad"}
    assert state["live"].id == live
    assert state["live"].live
    assert state["live"].changes == 1
    assert (state["live"].revision_status, state["live"].revision_source) == ("fetched", "r1")
    assert state["live"].last_change == "added"
    assert state["bad"].id == failed.asset_id
    assert (state["bad"].revision_status, state["bad"].last_change) == ("failed", "failed")


async def test_the_lock_reads_a_deleted_asset_and_a_tombstone(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await add(aconn, source_id, "gone")
    await assets.apply_change(aconn, Change(source_id, "gone", "deleted", "k2"))
    await assets.apply_change(aconn, Change(source_id, "tomb", "deleted", "k1"))
    gone, tomb = [await lock_asset(aconn, source_id, name) for name in ("gone", "tomb")]
    assert gone is not None
    assert (gone.id, gone.live, gone.changes, gone.last_change) == (asset_id, False, 2, "deleted")
    assert tomb is not None
    assert (tomb.live, tomb.current_revision_id, tomb.revision_status) == (False, None, None)


async def test_the_snapshot_holds_only_the_sources_own_assets(
    aconn: AConn, source_id: UUID
) -> None:
    other = (await assets_source(aconn)).id
    await add(aconn, other, "theirs")
    await add(aconn, source_id, "mine")
    assert set(await source_state(aconn, source_id)) == {"mine"}


async def assets_source(aconn: AConn) -> Any:
    return await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="fake")


async def test_lock_asset_reads_by_external_id_and_none_when_absent(
    aconn: AConn, source_id: UUID
) -> None:
    asset_id = await add(aconn, source_id, "doc")
    found = await lock_asset(aconn, source_id, "doc")
    assert found is not None
    assert found.id == asset_id
    assert found.changes == 1
    assert await lock_asset(aconn, source_id, "nothing") is None


async def test_lock_asset_holds_the_row_lock_and_a_purge_and_recreate_gives_another_id(
    aconn: AConn, source_id: UUID, connect: Callable[[], Awaitable[AConn]]
) -> None:
    asset_id = await add(aconn, source_id, "doc")
    other = await connect()
    async with aconn.transaction():
        await aconn.execute("SET LOCAL lock_timeout = '2s'")
        assert await lock_asset(aconn, source_id, "doc") is not None
        with pytest.raises(psycopg.errors.LockNotAvailable):
            await other.execute(
                "SELECT id FROM assets WHERE source_id = %s AND external_id = 'doc' "
                "FOR UPDATE NOWAIT",
                (source_id,),
            )
    # A purge (the row and its cascade) and a re-creation: the same external id, another id.
    await aconn.execute("UPDATE assets SET current_revision_id = NULL WHERE id = %s", (asset_id,))
    await aconn.execute("DELETE FROM assets WHERE id = %s", (asset_id,))
    assert await lock_asset(aconn, source_id, "doc") is None
    again = await add(aconn, source_id, "doc")
    found = await lock_asset(aconn, source_id, "doc")
    assert found is not None
    assert found.id == again
    assert again != asset_id


def state(**changes: Any) -> AssetState:
    base: dict[str, Any] = {
        "id": uuid4(),
        "external_id": "doc",
        "deleted_at": None,
        "current_revision_id": uuid4(),
        "changes": 3,
        "revision_status": "fetched",
        "revision_source": "r1",
        "last_change": "changed",
        "path": "docs/doc.txt",
        "collection": None,
        "coverage": "indexed",
        "evidence": uuid4(),
    }
    return AssetState(**(base | changes))


def test_changed_compares_id_deletion_revision_and_change_count() -> None:
    base = state()
    assert not changed(base, base)
    assert not changed(None, None)  # absent at the snapshot and still absent
    assert changed(None, base)  # created in between
    assert changed(base, None)  # purged in between
    assert changed(base, state(id=uuid4(), current_revision_id=base.current_revision_id, changes=3))
    assert changed(base, state(id=base.id, current_revision_id=base.current_revision_id, changes=3,
                               deleted_at=datetime.now(UTC)))  # fmt: skip
    assert changed(base, state(id=base.id, current_revision_id=uuid4(), changes=3))
    assert changed(base, state(id=base.id, current_revision_id=base.current_revision_id, changes=4))
    assert changed(base, state(id=base.id, current_revision_id=None, changes=3))
    # Evidence, coverage and the display fields are not part of it.
    assert not changed(
        base,
        state(
            id=base.id,
            current_revision_id=base.current_revision_id,
            changes=3,
            revision_status="failed",
            last_change="failed",
            coverage="stale",
        ),
    )


async def test_a_change_between_the_two_reads_of_a_snapshot_counts_as_after_it(
    aconn: AConn, source_id: UUID, connect: Callable[[], Awaitable[AConn]]
) -> None:
    """Without a transaction around them the two reads see two states. The item was deleted before
    both and is again after both, so only the number can tell, and only if it was read first."""
    await add(aconn, source_id, "doc")
    await assets.apply_change(aconn, Change(source_id, "doc", "deleted", "k2"))
    writer = await connect()

    class Between(CountingConnection):
        async def execute(self, query: Any, params: Any = None) -> Any:
            if self.statements == 1:
                await add(writer, source_id, "doc", "k3")
                await assets.apply_change(writer, Change(source_id, "doc", "deleted", "k4"))
            return await super().execute(query, params)

    spy = Between(aconn)
    seen_to, state = await snapshot.take(spy, source_id)  # type: ignore[arg-type]
    assert (spy.statements, state) == (2, {})
    async with aconn.transaction():
        now = await lock_asset(aconn, source_id, "doc")
        assert now is not None
        assert (now.live, now.changes) == (False, 4)
        assert not await snapshot.deleted_before(aconn, now, seen_to)


async def test_deleted_before_asks_for_a_deleted_asset_whose_last_change_the_snapshot_saw(
    aconn: AConn, source_id: UUID
) -> None:
    async def before(item: str, seen: SeenTo | None) -> bool:
        return await snapshot.deleted_before(aconn, await lock_asset(aconn, source_id, item), seen)

    assert await snapshot.seen_to(aconn, source_id) == SeenTo(0, None)
    await add(aconn, source_id, "live")
    await add(aconn, source_id, "gone")
    earlier = await snapshot.seen_to(aconn, source_id)
    await assets.apply_change(aconn, Change(source_id, "gone", "deleted", "k2"))
    last = await snapshot.seen_to(aconn, source_id)
    assert last.seq > earlier.seq > 0
    rows = await aconn.execute("SELECT id FROM asset_changes WHERE seq = %s", (last.seq,))
    assert await rows.fetchall() == [(last.row_id,)]
    await add(aconn, (await assets_source(aconn)).id, "theirs")
    assert await snapshot.seen_to(aconn, source_id) == last  # another source's do not count
    assert await before("gone", last)
    assert not await before("gone", SeenTo(last.seq - 1, last.row_id))
    assert not await before("gone", SeenTo(last.seq, uuid4()))  # M12-66: the row is not there
    assert not await before("gone", SeenTo(last.seq, None))
    assert not await before("gone", None)
    assert not await before("live", last)
    assert not await before("nothing", last)


async def test_a_rename_changes_only_the_change_count(aconn: AConn, source_id: UUID) -> None:
    """A sync that writes a row without moving ``deleted_at`` or the current revision (a rename,
    or a delete then a restore with no revision) is seen by the count alone."""
    await assets.apply_change(aconn, Change(source_id, "doc", "added", "k1", path="docs/a.md"))
    before = await lock_asset(aconn, source_id, "doc")
    await assets.apply_change(aconn, Change(source_id, "doc", "renamed", "k2", path="docs/b.md"))
    after = await lock_asset(aconn, source_id, "doc")
    assert before is not None
    assert after is not None
    assert (before.deleted_at, before.current_revision_id) == (
        after.deleted_at,
        after.current_revision_id,
    )
    assert changed(before, after)


async def test_a_delete_then_a_restore_changes_only_the_change_count(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, Change(source_id, "doc", "added", "k1", path="docs/a.md"))
    before = await lock_asset(aconn, source_id, "doc")
    await assets.apply_change(aconn, Change(source_id, "doc", "deleted", "k2"))
    await assets.apply_change(aconn, Change(source_id, "doc", "added", "k3", path="docs/a.md"))
    after = await lock_asset(aconn, source_id, "doc")
    assert before is not None
    assert after is not None
    assert (before.id, before.deleted_at, before.current_revision_id) == (
        after.id,
        after.deleted_at,
        after.current_revision_id,
    )
    assert changed(before, after)


def test_the_module_names_no_evidence_table() -> None:
    assert "permission_evidence" not in inspect.getsource(snapshot)


async def test_key_logged_is_scoped_to_the_asset_of_the_source(
    aconn: AConn, source_id: UUID
) -> None:
    await add(aconn, source_id, "one", "k1")
    assert await snapshot.key_logged(aconn, source_id, "one", "k1")
    assert not await snapshot.key_logged(aconn, source_id, "one", "other")
    assert not await snapshot.key_logged(aconn, source_id, "two", "k1")  # the key is per asset
    assert not await snapshot.key_logged(aconn, uuid4(), "one", "k1")


async def test_the_snapshot_holds_the_path(aconn: AConn, source_id: UUID) -> None:
    await add(aconn, source_id, "p1")
    await assets.apply_change(aconn, Change(source_id, "p1", "renamed", "k2", path="docs/moved.md"))
    found = (await source_state(aconn, source_id))["p1"]
    assert found.path == "docs/moved.md"


async def test_the_latest_change_of_two_written_in_one_transaction_is_the_later(
    aconn: AConn, source_id: UUID
) -> None:
    """``now()`` is one value for a whole transaction, so the order is the change's ``seq``."""
    async with aconn.transaction():
        await add(aconn, source_id, "twice")
        await failures.record_failed(
            aconn, source_id, "twice", "k2", path="docs/twice.md", reason="X", source_revision="r2"
        )
    assert (await source_state(aconn, source_id))["twice"].last_change == "failed"
    async with aconn.transaction():
        await assets.apply_change(
            aconn,
            Change(
                source_id, "twice", "changed", "k3", path="docs/twice.md", revision=fetched("r3")
            ),
        )
        await failures.record_failed(
            aconn, source_id, "twice", "k4", path="docs/twice.md", reason="X", source_revision="r4"
        )
        await assets.apply_change(
            aconn,
            Change(
                source_id, "twice", "changed", "k5", path="docs/twice.md", revision=fetched("r5")
            ),
        )
    assert (await source_state(aconn, source_id))["twice"].last_change == "changed"
