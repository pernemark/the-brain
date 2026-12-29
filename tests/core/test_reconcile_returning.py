"""An item that the catalog holds as deleted and the source lists again (``docs/work/M12-81.md``).

SYNTHETIC FIXTURES on the rig of ``retired_support``: real PostgreSQL, the fake connector and
store, the real ``sync``, ``reconcile`` and purge. What each item ends as was read off a reconcile
that still held the deleted items in its snapshot; all of it but the ceiling is the same there. A
returning item listed ``available`` is fetched; one listed ``skipped`` needs no content, so its
permissions are read in a group (``docs/work/M12-72.md``).
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Any

import psycopg
import pytest

from brain.core import item_writes, reconcile
from brain.core.catalog import checkpoints, purge, snapshot
from brain.core.connector_api import Change, Discovery, ItemGone, RateLimited
from brain.testing.fake_connector import revision_of
from tests.core.engine_support import make_job
from tests.core.group_support import Grouped
from tests.core.limit_support import ALL
from tests.core.retired_support import HoldRig, hold_rig

pytestmark = pytest.mark.anyio

MODES = ["fetch", "group"]
BY_SYNC, BY_RECONCILE, NEVER_LIVE = "by-sync", "by-reconcile", "never-live"
AND_FAILED, TOMBSTONE = "and-failed", "tombstone"
OLD, NEW = "old", "new"
SKIPPED = "too large"
FIRST = ["added", "deleted"]


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url, Grouped) as made:
        yield made


@dataclass(frozen=True)
class Item:
    """An item in the catalog. ``revisions`` are the revisions by their place in ``texts`` below,
    each with its status and reason; ``seen_by`` is what ``brain.permissions`` decides."""

    path: str
    live: bool
    kinds: list[str]
    revisions: list[tuple[str, str, str | None]]
    current: str | None
    coverage: tuple[str, str | None] | None
    evidence: tuple[str, list[str]] | None
    seen_by: list[str]


async def held(hold: HoldRig, item: str) -> Item:
    rig = hold.rig
    [(_, path, deleted, revision_id, evidence_id)] = [await rig.asset(item)]
    names = {revision(item, text): text for text in (OLD, NEW)}
    coverage = await rig.rows(
        "SELECT v.state, v.reason FROM coverage_items v JOIN assets a ON a.id = v.asset_id "
        "WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        item,
    )
    return Item(
        path,
        not deleted,
        [kind for kind, _ in await rig.changes(item)],
        [(names[r], status, reason) for r, status, reason in await rig.revisions(item)],
        None if revision_id is None else names[(await rig.current_revision(item))[0]],
        (coverage[0][0], coverage[0][1]) if coverage else None,
        None if evidence_id is None else await rig.current_evidence(item),
        await hold.seen_by(item),
    )


def content(item: str, text: str) -> bytes:
    return f"{text} {item}".encode()


def revision(item: str, text: str) -> str:
    return revision_of(content(item, text))


def put(hold: HoldRig, item: str, text: str, collection: str = "B") -> None:
    hold.rig.backend.add(
        item,
        f"docs/{text}/{item}.txt",
        content(item, text),
        principals=[hold.rig.principal("g")],
        collection=collection,
    )


async def ids(hold: HoldRig) -> dict[str, Any]:
    rows = await hold.rig.rows(
        "SELECT external_id, id FROM assets WHERE source_id = %s", hold.rig.source_id
    )
    return {row[0]: row[1] for row in rows}


async def delete_by_sync(hold: HoldRig, *items: str, collection: str = "B") -> None:
    for item in items:
        put(hold, item, OLD, collection)
    await hold.rig.sync()
    for item in items:
        hold.rig.backend.delete(item)
    await hold.rig.sync()


async def purge_deleted(hold: HoldRig, *items: str) -> None:
    """The real purge of these deleted items: tombstones."""
    async with await hold.connect() as conn:
        now = await hold.rig.one("SELECT now()")
        at = now - timedelta(days=30)
        await hold.rig.rows(
            "UPDATE assets SET deleted_at = %s WHERE external_id = ANY(%s) RETURNING 1",
            at,
            list(items),
        )
        [source] = [s for s in await purge.list_sources(conn, at) if s.id == hold.rig.source_id]
        due = await purge.due_page(conn, source.id, at, None, 5000)
        async with conn.transaction():
            await purge.hold(conn, source, due, now)
            found = await purge.still_due(conn, due, at)
            assert len(found) == len(items)
            await purge.purge_items(conn, found)


def list_again(hold: HoldRig, mode: str, *items: str, collection: str = "B") -> None:
    """The source lists them again, with new content and at a new path; no event."""
    for item in items:
        hold.quietly(partial(put, hold, item, NEW, collection))
        if mode == "group":
            hold.rig.backend.skipped[item] = SKIPPED


async def deleted_in_every_way(hold: HoldRig) -> None:
    """One item for each way an item gets to be deleted. The last change of the source is the
    tombstone's."""
    put(hold, BY_RECONCILE, OLD)
    await delete_by_sync(hold, BY_SYNC, AND_FAILED, TOMBSTONE)
    hold.quietly(partial(hold.rig.backend.remove, BY_RECONCILE))
    await hold.rig.reconcile()
    await hold.report(Change("deleted", NEVER_LIVE, "seen-deleted"))
    async with await hold.connect() as conn, conn.transaction():
        now = hold.rig.clock()
        await checkpoints.lock(conn, hold.rig.source_id, now)
        await item_writes.record_failure(
            conn, hold.rig.source_id, AND_FAILED, "a-late-event", path="docs/x.txt",
            reason="contract_violation", collection_external_id="B", title=None,
            source_revision=revision(AND_FAILED, NEW), now=now,
        )  # fmt: skip
    await purge_deleted(hold, TOMBSTONE)


@pytest.mark.parametrize("mode", MODES)
async def test_an_item_that_returns_is_the_same_item(hold: HoldRig, mode: str) -> None:
    await deleted_in_every_way(hold)
    before = await ids(hold)
    last = await hold.rig.one(
        "SELECT a.external_id FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.source_id = %s ORDER BY c.seq DESC LIMIT 1",
        hold.rig.source_id,
    )
    assert last == TOMBSTONE  # its number is the highest of the source
    old = (OLD, "fetched", None)
    logs = {
        BY_SYNC: (FIRST, [old]),
        BY_RECONCILE: (FIRST, [old]),
        NEVER_LIVE: (["deleted"], []),
        AND_FAILED: ([*FIRST, "failed"], [old]),
        TOMBSTONE: (["deleted"], []),
    }
    list_again(hold, mode, *logs)
    connector = hold.connector
    assert isinstance(connector, Grouped)
    connector.calls.clear()
    await hold.rig.reconcile()
    assert await ids(hold) == before
    for item, (kinds, revisions) in logs.items():
        if mode == "group" and revisions:  # it holds text: stays deleted (M12-100 amendment 7)
            assert await hold.deleted(item), item
            assert not await hold.seen_by(item), item
            continue
        returned = (NEW, "fetched", None) if mode == "fetch" else (NEW, "skipped", SKIPPED)
        assert await held(hold, item) == Item(
            path=f"docs/{NEW}/{item}.txt",
            live=True,
            kinds=[*kinds, "restored"],
            revisions=[*revisions, returned],
            current=NEW,
            coverage=("indexed", None) if mode == "fetch" else ("skipped", SKIPPED),
            evidence=("known", [hold.rig.principal("g")]),
            seen_by=ALL,
        ), item
    assert await hold.counts() == (
        {"restored": 5, "fetched": 5} if mode == "fetch" else {"restored": 2}
    )
    if mode == "fetch":
        assert {call[1] for call in connector.calls if call[0] == "fetch"} == set(logs)
    else:
        assert not [call for call in connector.calls if call[0] == "fetch"]
        assert any(set(logs) <= set(group) for group in connector.groups)


@pytest.mark.parametrize("mode", MODES)
async def test_an_item_deleted_by_the_attempt_before_returns_in_the_next(
    hold: HoldRig, mode: str
) -> None:
    items = ("one", "two")
    for item in items:
        put(hold, item, OLD)
    await hold.rig.sync()
    before = await ids(hold)
    for item in items:
        hold.quietly(partial(hold.rig.backend.remove, item))
    job = make_job("reconcile", hold.rig.source_id)
    hold.connector.fail_permissions[next(iter(hold.rig.backend.items))] = RateLimited(1)
    with pytest.raises(RateLimited):  # after its writes: the deletions are committed
        await reconcile.reconcile(hold.rig.env, job)
    assert [await hold.deleted(item) for item in items] == [True, True]
    hold.connector.fail_permissions.clear()
    list_again(hold, mode, *items)
    await reconcile.reconcile(hold.rig.env, dataclasses.replace(job, attempts=2))
    assert await ids(hold) == before
    [(kind, run, counts)] = await hold.rig.rows(
        "SELECT kind, id, counts FROM sync_runs WHERE source_id = %s AND kind = 'reconcile'",
        hold.rig.source_id,
    )
    assert kind == "reconcile"
    assert counts.get("skipped_concurrent") is None
    if mode == "group":  # both hold text and have none to come back with: they stay deleted
        assert counts.get("restored") is None
        assert [await hold.deleted(item) for item in items] == [True, True]
        return
    assert counts["restored"] == 2
    for item in items:
        assert (await hold.rig.changes(item))[1:] == [
            ("deleted", f"reconcile:{run}:deleted"),
            ("restored", f"reconcile:{run}:added"),
        ]
        assert await hold.seen_by(item) == ALL


async def test_a_deleted_item_that_the_guard_refuses_stays_deleted_and_logs_the_failure(
    hold: HoldRig,
) -> None:
    """Without a path the failure record takes the stored one's, which only the locked state has."""
    items = ("with-a-path", "without-a-path")
    await delete_by_sync(hold, *items)
    before = await ids(hold)
    list_again(hold, "fetch", *items)
    hold.refuse_listing(*items)
    refuse = hold.connector.edit_discovery
    assert refuse is not None

    def without_path(found: Discovery) -> Discovery:
        result = refuse(found)
        for item in result.items:
            if item.ref.external_id == "without-a-path":
                object.__setattr__(item.ref, "path", "docs/\x00")
        return result

    hold.connector.edit_discovery = without_path
    await hold.rig.reconcile()
    assert await ids(hold) == before
    for item in items:
        assert await held(hold, item) == Item(
            path=f"docs/{OLD}/{item}.txt",
            live=False,
            kinds=[*FIRST, "failed"],
            revisions=[(OLD, "fetched", None)],
            current=OLD,
            coverage=None,
            evidence=("known", [hold.rig.principal("g")]),
            seen_by=[],
        )
    assert await hold.counts() == {"failed": 2}


@pytest.mark.parametrize("mode", MODES)
async def test_a_deleted_item_of_a_retired_collection_stays_as_it_is(
    hold: HoldRig, mode: str
) -> None:
    items = ("one", "two")
    await delete_by_sync(hold, *items, collection="A")
    await hold.retire("A")
    before = await hold.contents(items)
    list_again(hold, mode, *items, collection="A")
    hold.forget_reads()
    await hold.rig.reconcile()
    assert await hold.contents(items) == before
    assert not set(items) & set(hold.reads())
    assert [await hold.seen_by(item) for item in items] == [[], []]
    assert await hold.counts() == {"retired": 4}  # with the two live items of the rig


async def test_a_deleted_item_whose_fetch_finds_it_gone_stays_as_it_is(hold: HoldRig) -> None:
    await delete_by_sync(hold, "one")
    before = await hold.contents(["one"])
    list_again(hold, "fetch", "one")
    hold.connector.fail_fetch["one"] = ItemGone("gone")
    await hold.rig.reconcile()
    assert await hold.contents(["one"]) == before
    assert await hold.counts() == {}


# --- the ceiling (criterion 1) ----------------------------------------------------------------

LIVE, GONE = 100, 2000


class Counting(psycopg.AsyncCursor[Any]):
    """Notes how many rows each statement gave."""

    given: list[tuple[int, str]]

    async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        result = await super().execute(query, *args, **kwargs)
        self.given.append((self.rowcount, str(query)))
        return result


def counted(hold: HoldRig) -> tuple[Callable[[], Any], list[tuple[int, str]]]:
    given: list[tuple[int, str]] = []
    factory = type("Cursor", (Counting,), {"given": given})
    connect = hold.rig.env.connect

    @asynccontextmanager
    async def counting() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with connect() as conn:
            before, conn.cursor_factory = conn.cursor_factory, factory
            try:
                yield conn
            finally:
                conn.cursor_factory = before

    return counting, given


async def many_deleted(hold: HoldRig) -> tuple[list[str], list[str]]:
    """``LIVE`` live items in all, and ``GONE`` deleted ones, of which the second half are
    tombstones of the purge."""
    for number in range(LIVE - len(hold.rig.backend.items)):
        put(hold, f"live-{number:04d}", OLD)
    await hold.rig.sync()
    names = [f"gone-{number:04d}" for number in range(GONE)]
    await hold.rig.rows(  # as ``assets.apply_change`` leaves them, in one statement
        "WITH gone AS (INSERT INTO assets (source_id, external_id, path, deleted_at) "
        "SELECT %s, name, 'docs/' || name, now() FROM unnest(%s::text[]) AS n(name) RETURNING id) "
        "INSERT INTO asset_changes (asset_id, kind, change_key) "
        "SELECT id, kind, kind FROM gone CROSS JOIN (VALUES (1, 'added'), (2, 'deleted')) "
        "AS k(place, kind) ORDER BY place",
        hold.rig.source_id,
        names,
    )
    kept, purged = names[: GONE // 2], names[GONE // 2 :]
    await purge_deleted(hold, *purged)
    return kept, purged


async def test_a_reconcile_holds_the_live_items_of_its_source_only(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ceiling: what a reconcile reads and holds of its source does not grow with the items
    that it ever deleted."""
    await many_deleted(hold)
    connect, given = counted(hold)
    monkeypatch.setattr(hold.rig, "env", dataclasses.replace(hold.rig.env, connect=connect))
    at_discover: list[int] = []

    async def discovering() -> None:
        at_discover.append(len(given))

    hold.connector.hooks["discover"] = discovering
    await hold.rig.reconcile()
    before_discover = given[: at_discover[0]]
    assert max(rows for rows, _ in before_discover) == LIVE
    assert [rows for rows, query in before_discover if "a.external_id" in query] == [LIVE]
    async with await hold.connect() as conn:
        state = await snapshot.source_state(conn, hold.rig.source_id)
    assert len(state) == LIVE
    assert all(item.live for item in state.values())


async def test_a_reconcile_beside_many_deleted_items_writes_what_the_source_lists(
    hold: HoldRig,
) -> None:
    kept, purged = await many_deleted(hold)
    before = await ids(hold)
    back = [*kept[:10], *purged[:10]]
    others = [*kept[10:], *purged[10:]]
    untouched = await hold.contents(others)
    list_again(hold, "fetch", *back)
    changed, gone = ["live-0000", "live-0001"], ["live-0002", "live-0003", "live-0004"]
    for item in changed:
        hold.quietly(partial(hold.edit, item))
    for item in gone:
        hold.quietly(partial(hold.rig.backend.remove, item))
    await hold.rig.reconcile()
    assert await hold.counts() == {
        "restored": len(back), "changed": 2, "fetched": len(back) + 2, "deleted": 3
    }  # fmt: skip
    assert await ids(hold) == before
    assert await hold.contents(others) == untouched
    live = {
        row[0]
        for row in await hold.rig.rows(
            "SELECT external_id FROM assets WHERE source_id = %s AND deleted_at IS NULL",
            hold.rig.source_id,
        )
    }
    assert live == set(hold.rig.backend.items)
    assert [k for k, _ in await hold.rig.changes(back[0])] == [*FIRST, "restored"]
    assert [k for k, _ in await hold.rig.changes(back[-1])] == ["deleted", "restored"]
    assert [await hold.seen_by(item) for item in (back[0], back[-1])] == [ALL, ALL]
