"""A reconcile writes the link of an item it lists (``docs/work/M12-106.md`` criteria 1 to 3).

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and store.
The mutation a test turns red on is in its docstring. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import psycopg
import pytest

from brain.core.catalog import evidence
from brain.core.connector_api import ConnectorError, ItemDenied, ItemTooLarge, PermissionUnknown
from brain.permissions import collection_states
from tests.core.engine_support import HookedConnector, Rig, make_rig, reconcile_between
from tests.core.listed_link_support import MOVED, links, lists_links, usual
from tests.mcp.older_support import AFTER, BEFORE, extract, readers

pytestmark = pytest.mark.anyio


class Ungiven(HookedConnector):
    """``still_gives`` can be told to give nothing: the read is held back (M12-100)."""

    gives = True

    async def still_gives(self, source: Any, refs: Any) -> frozenset[str]:
        return await super().still_gives(source, refs) if self.gives else frozenset()


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=Ungiven) as made:
        lists_links(made)
        yield made


async def held(rig: Rig, *exts: str) -> None:
    for ext in exts:
        rig.add(ext, f"text of {ext}".encode(), "g")
    await rig.sync()
    await rig.reconcile()


async def counts(rig: Rig) -> dict[str, Any]:
    return (await rig.runs())[-1][2]


async def catalog(rig: Rig) -> list[tuple[Any, ...]]:
    return await rig.rows("SELECT count(*), max(seq) FROM asset_changes")


# --- criterion 1: the link moved and nothing else -------------------------------------------------


async def test_a_link_that_moved_is_written_without_a_fetch_or_a_change_row(rig: Rig) -> None:
    """Red on: the asset alone, or the revision alone, is written; the field is dropped by the
    core's own copy."""
    await held(rig, "a")
    fetched, changes = list(rig.connector.fetched), await catalog(rig)
    rig.backend.links["a"] = MOVED
    await rig.reconcile()
    assert await links(rig, "a") == (MOVED, MOVED)
    assert rig.connector.fetched == fetched
    assert await catalog(rig) == changes
    await extract(rig)
    async with readers(rig, [rig.principal("g")], []) as seen:
        body = await seen.body(BEFORE, "a")
    assert f'"link":"{MOVED}"'.encode() in body
    assert usual("a").encode() not in body


async def test_whom_the_reconcile_lets_in_never_gets_the_former_link(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader that was not there before asks after each statement of the run. Red on: the link is
    written after the evidence in a transaction of its own."""
    await held(rig, "a")
    await extract(rig)
    rig.backend.set_permissions("a", [rig.principal("g"), rig.principal("late")])
    rig.backend.links["a"] = MOVED
    asset = str((await rig.asset("a"))[0])
    async with readers(rig, [], [rig.principal("late")]) as seen:
        bearer = seen.mcp.bearer(AFTER)
        real = psycopg.AsyncConnection.execute
        asking = False
        answers: list[bytes] = []

        async def execute(conn: Any, *args: Any, **kwargs: Any) -> Any:
            nonlocal asking
            found = await real(conn, *args, **kwargs)
            if not asking:
                asking = True
                try:
                    answers.append((await seen.mcp.direct(f"/read/{asset}", bearer)).content)
                finally:
                    asking = False
            return found

        monkeypatch.setattr(psycopg.AsyncConnection, "execute", execute)
        await rig.reconcile()
        monkeypatch.undo()
        answers.append(await seen.body(AFTER, "a"))
    let_in = [body for body in answers if b'"status":"ok"' in body]
    assert len(let_in) >= 1
    assert len(answers) > len(let_in)  # it asked before it was let in, too
    for body in let_in:
        assert usual("a").encode() not in body
        assert MOVED.encode() in body


async def test_a_link_that_moves_before_the_fetch_is_that_of_the_fetch(rig: Rig) -> None:
    """M05-26 criterion 10: the link moves between ``discover`` and ``fetch`` of one reconcile, and
    what the ``fetch`` gave stands. Red on: the listing's link written over content just brought."""
    rig.add("a", b"text of a", "g")

    async def moved() -> None:
        rig.backend.links["a"] = MOVED

    rig.connector.hooks["discovered"] = moved
    await rig.reconcile()
    assert rig.connector.fetched == ["a"]
    assert await links(rig, "a") == (MOVED, MOVED)


# --- criterion 2: what is not written -------------------------------------------------------------


async def test_a_listing_without_the_field_writes_no_link(rig: Rig) -> None:
    await held(rig, "a")
    rig.backend.lists_links = False
    rig.backend.links["a"] = MOVED
    await rig.reconcile()
    assert await links(rig, "a") == (usual("a"), usual("a"))


async def test_the_same_link_changes_no_row(rig: Rig) -> None:
    """A trigger notes every row whose link a statement sets. Red on: the link is written whether
    or not it differs."""
    await held(rig, "a")
    await note_link_writes(rig)
    await rig.reconcile()
    assert await rig.rows("SELECT * FROM link_writes") == []
    rig.backend.links["a"] = MOVED
    await rig.reconcile()
    written = await rig.rows("SELECT relation FROM link_writes ORDER BY 1")
    assert written == [("asset_revisions",), ("assets",)]


async def note_link_writes(rig: Rig) -> None:
    await rig.rows("CREATE TABLE link_writes (relation text)")
    await rig.rows(
        "CREATE FUNCTION note_link_write() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN INSERT INTO link_writes VALUES (TG_TABLE_NAME); RETURN NEW; END $$"
    )
    for table, columns in (
        ("assets", "canonical_url"),
        ("asset_revisions", "canonical_url, link_history"),
    ):
        await rig.rows(
            f"CREATE TRIGGER noted AFTER UPDATE OF {columns} ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION note_link_write()"
        )


def fails(rig: Rig, how: str) -> None:
    """The reconcile's fetch of ``a`` gives no content: it failed, or the store refuses it."""
    if how == "failed":
        rig.connector.fail_fetch["a"] = ConnectorError("a passing error")
    elif how == "refused":
        rig.store.put = _refuses  # type: ignore[method-assign]
    else:
        rig.connector.gives = False  # type: ignore[attr-defined]


async def _refuses(*args: Any, **kwargs: Any) -> Any:
    from brain.core.content_store import ContentStoreError

    raise ContentStoreError("refused")


def rename(rig: Rig) -> None:
    rig.backend.rename("a", "docs/moved/a.txt")


def edit(rig: Rig) -> None:
    rig.backend.change("a", b"another text")


def move(rig: Rig) -> None:
    rig.backend.items["a"].collection = "c2"


def leave(rig: Rig) -> None:
    """Out of every collection: the stored one stays where the item is not fetched."""
    rig.backend.items["a"].collection = None


@pytest.mark.parametrize("how", ["failed", "refused", "not confirmed"])
@pytest.mark.parametrize(
    "what", [rename, edit, move, leave], ids=["path", "revision", "collection", "no collection"]
)
async def test_an_entry_that_is_not_the_stored_item_writes_no_link(
    rig: Rig, what: Callable[[Rig], None], how: str
) -> None:
    """Red on: the path, the revision or the collection is not compared."""
    rig.backend.collection("c1", "One")
    rig.backend.collection("c2", "Two")
    rig.backend.add("a", "docs/a.txt", b"one", principals=[rig.principal("g")], collection="c1")
    await rig.sync()
    await rig.reconcile()
    before = await rig.asset("a")
    what(rig)
    rig.backend.links["a"] = MOVED
    fails(rig, how)
    try:
        await rig.reconcile()
    except Exception:
        assert how == "refused"
    stored = await rig.one(
        "SELECT a.path, k.external_id, r.source_revision FROM assets a "
        "LEFT JOIN collections k ON k.id = a.collection_id "
        "JOIN asset_revisions r ON r.id = a.current_revision_id WHERE a.id = %s",
        before[0],
    )
    item = rig.backend.items["a"]
    from brain.testing.fake_backend import revision_of

    if stored != (item.path, item.collection, revision_of(item.content)):
        assert await links(rig, "a") == (usual("a"), usual("a"))
    else:  # the write itself brought the item to the entry: then the entry's link is true of it
        assert await links(rig, "a") == (MOVED, MOVED)


async def test_an_entry_without_a_revision_writes_no_link(rig: Rig) -> None:
    await held(rig, "a")
    rig.connector.without_revision.add("a")
    rig.connector.fail_fetch["a"] = ConnectorError("a passing error")
    rig.backend.links["a"] = MOVED
    await rig.reconcile()
    assert await links(rig, "a") == (usual("a"), usual("a"))


async def test_a_deleted_item_gets_no_link(rig: Rig) -> None:
    await held(rig, "a")
    rig.backend.delete("a")
    await rig.sync()
    rig.backend.items["a"].deleted = False  # the source lists it again, without an event
    rig.connector.fail_fetch["a"] = ConnectorError("a passing error")
    rig.backend.links["a"] = MOVED
    await rig.reconcile()
    assert (await rig.asset("a"))[2] is True
    assert await links(rig, "a") == (usual("a"), usual("a"))


async def test_an_item_a_sync_changed_since_the_snapshot_keeps_the_syncs_link(rig: Rig) -> None:
    """Red on: the link is written for an item another run changed since the snapshot."""
    await held(rig, "a")
    rig.backend.links["a"] = "https://example.invalid/listed/a"
    newer = "https://example.invalid/fetched/a"

    async def between() -> None:
        rig.backend.links["a"] = newer
        for content in (b"another", b"text of a"):  # changed, and back to what was listed
            rig.backend.change("a", content)
            await rig.sync()

    await reconcile_between(rig, "discovered", between)
    reconciles = [found for kind, _, found in await rig.runs() if kind == "reconcile"]
    assert reconciles[-1]["skipped_concurrent"] == 1
    assert await links(rig, "a") == (newer, newer)


async def test_an_item_of_a_retired_collection_keeps_its_link(rig: Rig) -> None:
    rig.backend.collection("c1", "One")
    rig.backend.add("a", "docs/a.txt", b"one", principals=[rig.principal("g")], collection="c1")
    await rig.sync()
    await rig.reconcile()
    found = await rig.one("SELECT id FROM collections WHERE source_id = %s", rig.source_id)
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        assert await collection_states.retire(conn, found) is not None
    rig.backend.links["a"] = MOVED
    await rig.reconcile()
    assert await links(rig, "a") == (usual("a"), usual("a"))


# --- criterion 3: written all the same ------------------------------------------------------------


async def test_a_read_that_is_held_back_still_writes_the_link(rig: Rig) -> None:
    """Red on: the link is written only with a recorded read."""
    await held(rig, "a")
    rig.backend.links["a"] = MOVED
    rig.connector.gives = False  # type: ignore[attr-defined]
    await rig.reconcile()
    assert await links(rig, "a") == (MOVED, MOVED)


async def test_an_item_hidden_by_another_still_gets_its_link(rig: Rig) -> None:
    await held(rig, "a")
    rig.backend.links["a"] = MOVED

    async def hide() -> None:
        async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
            asset = (await rig.asset("a"))[0]
            async with conn.transaction():
                await evidence.record_unreadable(conn, asset, "error", rig.clock())

    await reconcile_between(rig, "permissions_read", hide)
    assert (await counts(rig))["left_hidden"] == 1
    assert await links(rig, "a") == (MOVED, MOVED)


async def test_an_error_of_the_permissions_still_writes_the_link(rig: Rig) -> None:
    await held(rig, "a")
    rig.backend.links["a"] = MOVED
    rig.connector.fail_permissions["a"] = PermissionUnknown("unreadable")
    await rig.reconcile()
    assert (await rig.current_evidence("a"))[0] != "known"
    assert await links(rig, "a") == (MOVED, MOVED)


@pytest.mark.parametrize(
    ("error", "status"), [(ItemTooLarge("big"), "skipped"), (ItemDenied("no"), "denied")]
)
async def test_a_current_revision_that_was_not_fetched_gets_the_link(
    rig: Rig, error: Exception, status: str
) -> None:
    rig.add("a", b"one", "g")
    rig.connector.fail_fetch["a"] = error
    await rig.sync()
    assert (await rig.current_revision("a"))[1] == status
    rig.backend.links["a"] = MOVED
    await rig.reconcile()
    assert (await links(rig, "a"))[1] == MOVED


async def test_an_item_that_is_stale_and_kept_gets_the_link(rig: Rig) -> None:
    await held(rig, "a")
    rig.backend.change("a", b"text of a")  # the same content again, and its fetch fails once
    rig.connector.fail_fetch["a"] = ConnectorError("a passing error")
    await rig.sync()
    stored = await links(rig, "a")
    rig.backend.links["a"] = MOVED
    await rig.reconcile()  # fetched again, fails again, kept
    assert stored == (usual("a"), usual("a"))
    assert await links(rig, "a") == (MOVED, MOVED)
