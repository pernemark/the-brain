"""The writes that a sync's batch and a reconcile make on one item, for the tests of the locks they
take (``docs/work/M12-91.md``). Real PostgreSQL, the catalog's own functions, synthetic data only.

No test decides anything by time: a session is held in an open transaction, and another either ends
its statement meanwhile or is seen in ``pg_stat_activity`` waiting for it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4

from brain.core import ingest_writes
from brain.core.catalog import assets, evidence, failures, snapshot
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.engine_counts import Counts
from brain.search import index_ledger
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import past, sha

HANG = 60.0
"""A guard against a test that would wait for ever; nothing is decided by it."""

STORED = past(60)
NEWER, OLDER = past(10), past(30)
"""When the first of two writers read the source, and the second."""
NOW = past(5)
"""The platform's clock at the reads."""


@dataclass(frozen=True)
class Item:
    source_id: UUID
    external_id: str
    asset_id: UUID
    revision_id: UUID


async def an_item(conn: AConn, source_id: UUID) -> Item:
    """A live item with a fetched revision ``r1`` and known evidence."""
    external_id = f"item-{uuid4()}"
    applied = await assets.apply_change(
        conn,
        Change(
            source_id,
            external_id,
            "added",
            "stored",
            path="docs/a.md",
            title="Stored",
            revision=RevisionInput("r1", content_hash=sha("r1")),
        ),
    )
    assert applied.asset_id is not None
    assert applied.revision_id is not None
    await evidence.record(conn, applied.asset_id, "known", ["team:group/stored"], STORED)
    return Item(source_id, external_id, applied.asset_id, applied.revision_id)


# --- the kinds of write: what each says of the item is its result ------------------------------


@dataclass(frozen=True)
class Turn:
    """Which of two writers writes: its keys and values are its own."""

    name: str
    read_at: datetime


FIRST, SECOND = Turn("first", NEWER), Turn("second", OLDER)
Write = Callable[[AConn, Item, Turn], Awaitable[object]]


async def _apply(conn: AConn, item: Item, turn: Turn, kind: str, **fields: Any) -> object:
    change = Change(item.source_id, item.external_id, kind, f"{kind}-{turn.name}", **fields)
    done = await assets.apply_change(conn, change)
    return done.applied, done.kind


async def change(conn: AConn, item: Item, turn: Turn) -> object:
    new = RevisionInput(f"new-{turn.name}", content_hash=sha(turn.name))
    return await _apply(
        conn, item, turn, "changed", path="docs/a.md", title=turn.name, revision=new
    )


async def seen_again(conn: AConn, item: Item, turn: Turn) -> object:
    """A change that comes with the revision the item has."""
    same = RevisionInput("r1", content_hash=sha("r1"))
    return await _apply(
        conn, item, turn, "changed", path="docs/a.md", title=turn.name, revision=same
    )


async def deletion(conn: AConn, item: Item, turn: Turn) -> object:
    return await _apply(conn, item, turn, "deleted")


async def read(conn: AConn, item: Item, turn: Turn) -> object:
    """A read of the item's permissions; the first writer's is the newer one."""
    principals = [f"team:group/{turn.name}"]
    done = await evidence.record(conn, item.asset_id, "known", principals, turn.read_at)
    return done.is_current


async def hiding(conn: AConn, item: Item, turn: Turn) -> object:
    unused = cast(Any, None)  # no connector and no store: hiding reads neither
    counts = Counts()
    ctx = ingest_writes.Context(
        item.source_id, unused, unused, unused, lambda: turn.read_at, counts
    )
    await ingest_writes.hide(ctx, conn, item.external_id)
    return counts.as_dict()


async def failure(conn: AConn, item: Item, turn: Turn) -> object:
    done = await failures.record_failed(
        conn,
        item.source_id,
        item.external_id,
        f"failed-{turn.name}",
        path="docs/a.md",
        reason="InvalidInput",
        source_revision=f"refused-{turn.name}",
    )
    return done.asset_deleted, done.logged


async def locked(conn: AConn, item: Item, turn: Turn) -> object:
    """``lock_asset`` alone: what it says of the item, without the ids."""
    state = await snapshot.lock_asset(conn, item.source_id, item.external_id)
    if state is None:
        return None
    nothing = UUID(int=0)
    said = replace(state, id=nothing, external_id="", current_revision_id=None, evidence=None)
    return replace(said, deleted_at=None), state.live


WRITES: dict[str, Write] = {
    "change": change,
    "revision seen again": seen_again,
    "deletion": deletion,
    "evidence": read,
    "hiding": hiding,
    "failure": failure,
    "lock_asset": locked,
}


async def save(conn: AConn, *items: Item) -> None:
    """What the index job writes of these items as they were stored, in the caller's transaction."""
    rows: list[tuple[object, ...]] = [
        (
            item.asset_id,
            item.source_id,
            item.revision_id,
            "no_extractor",
            None,
            None,
            bytes(32),
            "layout",
            "index",
            1,
            None,
            STORED,
        )
        for item in items
    ]
    await index_ledger.save(conn, rows, [])


# --- what is in the catalog ---------------------------------------------------------------------

_EVIDENCE = "e.status, e.principals, e.read_at"
_STATE = {
    "asset": "SELECT a.path, a.title, a.canonical_url, a.deleted_at IS NOT NULL, "
    f"r.source_revision, {_EVIDENCE} FROM assets a "
    "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
    "LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id WHERE a.id = %s",
    "revisions": "SELECT r.source_revision, r.crawl_status, r.reason, r.content_hash, "
    f"{_EVIDENCE} FROM asset_revisions r LEFT JOIN permission_evidence e ON e.id = r.evidence_id "
    "WHERE r.asset_id = %s ORDER BY r.source_revision",
    "changes": "SELECT kind, source_revision, old_path, new_path, change_key FROM asset_changes "
    "WHERE asset_id = %s ORDER BY seq",
    "evidence": f"SELECT {_EVIDENCE} FROM permission_evidence e WHERE e.asset_id = %s "
    "ORDER BY e.read_at, e.status, e.principals",
}


async def rows(conn: AConn, query: str, *params: object) -> list[tuple[Any, ...]]:
    return await (await conn.execute(query.encode(), params)).fetchall()


async def state(conn: AConn, item: Item) -> dict[str, list[tuple[Any, ...]]]:
    """Everything the catalog says of the item, without ids and the database's own times."""
    return {name: await rows(conn, query, item.asset_id) for name, query in _STATE.items()}


# --- sessions that wait --------------------------------------------------------------------------


@asynccontextmanager
async def begun(work: Coroutine[Any, Any, object]) -> AsyncIterator[asyncio.Task[object]]:
    """``work`` as a task, which is not left behind when the test fails."""
    task = asyncio.create_task(work)
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def waits(observer: AConn, task: asyncio.Task[object], holder: AConn) -> bool:
    """Whether the work of ``task`` waits for a lock of ``holder``, which does nothing meanwhile:
    False only when it has ended."""
    query = (
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE wait_event_type = 'Lock' AND %s = ANY(pg_blocking_pids(pid))"
    )
    async with asyncio.timeout(HANG):
        while not task.done():
            if await rows(observer, query, holder.info.backend_pid) != [(0,)]:
                return True
            await asyncio.sleep(0.002)
    return False


async def result(task: asyncio.Task[object]) -> object:
    async with asyncio.timeout(HANG):
        return await task
