"""``assets.apply_change`` on real PostgreSQL: idempotency (D8), rename, deletion (D13), restore."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import assets, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.errors import CatalogError, InvalidInput, RevisionConflict
from brain.core.catalog.revisions import RevisionInput
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import sha

pytestmark = pytest.mark.anyio


async def rows(conn: AConn, query: str, *params: Any) -> list[tuple[Any, ...]]:
    cursor = await conn.execute(query.encode(), params)
    return await cursor.fetchall()


async def count(conn: AConn, query: str, *params: Any) -> int:
    return int((await rows(conn, query, *params))[0][0])


def added(source_id: UUID, ext: str = "doc-1", key: str = "c1", **kw: Any) -> Change:
    kw.setdefault("path", "docs/a.md")
    kw.setdefault("revision", RevisionInput("rev-1", content_hash=sha("rev-1")))
    return Change(source_id=source_id, external_id=ext, kind="added", change_key=key, **kw)


async def totals(conn: AConn, source_id: UUID) -> tuple[int, int, int]:
    """Assets, revisions and change rows of one source."""
    return (
        await count(conn, "SELECT count(*) FROM assets WHERE source_id = %s", source_id),
        await count(
            conn,
            "SELECT count(*) FROM asset_revisions r JOIN assets a ON a.id = r.asset_id "
            "WHERE a.source_id = %s",
            source_id,
        ),
        await count(
            conn,
            "SELECT count(*) FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
            "WHERE a.source_id = %s",
            source_id,
        ),
    )


async def log(conn: AConn, asset_id: UUID) -> list[tuple[str, str | None, str | None]]:
    found = await rows(
        conn,
        "SELECT kind, old_path, new_path FROM asset_changes WHERE asset_id = %s "
        "ORDER BY observed_at, kind",
        asset_id,
    )
    return [(r[0], r[1], r[2]) for r in found]


# --- the first observation ------------------------------------------------------------------


async def test_added_creates_the_asset_its_revision_and_the_log_row(
    aconn: AConn, source_id: UUID
) -> None:
    collection = await sources.upsert_collection(aconn, source_id, "repo", "Repo")
    result = await assets.apply_change(
        aconn,
        added(
            source_id,
            title="Doc",
            canonical_url="https://example.test/doc-1",
            collection_id=collection.id,
            revision=RevisionInput(
                "rev-1", content_hash=sha("rev-1"), media_type="text/markdown", owner="alice"
            ),
        ),
    )
    assert (result.applied, result.kind) == (True, "added")
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert (asset.id, asset.path, asset.title, asset.collection_id) == (
        result.asset_id,
        "docs/a.md",
        "Doc",
        collection.id,
    )
    assert asset.canonical_url == "https://example.test/doc-1"
    assert asset.deleted_at is None
    assert asset.current_revision_id == result.revision_id
    [revision] = await rows(
        aconn,
        "SELECT source_revision, content_hash, media_type, owner, crawl_status, fetched_at "
        "FROM asset_revisions WHERE id = %s",
        result.revision_id,
    )
    assert revision[:5] == ("rev-1", sha("rev-1"), "text/markdown", "alice", "fetched")
    assert revision[5].tzinfo is not None
    assert await log(aconn, asset.id) == [("added", None, "docs/a.md")]


async def test_current_evidence_is_null_until_evidence_is_recorded(
    aconn: AConn, source_id: UUID
) -> None:
    result = await assets.apply_change(aconn, added(source_id))
    assert result.asset_id is not None
    assert await assets.current_evidence_id(aconn, result.asset_id) is None


# --- 3. idempotency (D8) --------------------------------------------------------------------


async def test_applying_the_same_change_twice_leaves_one_of_each(
    aconn: AConn, source_id: UUID
) -> None:
    change = added(source_id)
    first = await assets.apply_change(aconn, change)
    second = await assets.apply_change(aconn, change)
    assert await totals(aconn, source_id) == (1, 1, 1)
    assert (first.applied, second.applied) == (True, False)
    assert (second.asset_id, second.change_id, second.revision_id) == (
        first.asset_id,
        first.change_id,
        first.revision_id,
    )
    assert second.kind == "added"


async def test_a_replayed_change_does_not_overwrite_newer_state(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id, key="c1", title="Old"))
    await assets.apply_change(
        aconn,
        Change(source_id, "doc-1", "changed", "c2", title="New"),
    )
    await assets.apply_change(aconn, added(source_id, key="c1", title="Old"))  # replay of c1
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.title == "New"


async def test_changes_with_different_keys_are_different_events(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id, key="c1"))
    await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            "changed",
            "c2",
            revision=RevisionInput("rev-2", content_hash=sha("rev-2")),
        ),
    )
    assert await totals(aconn, source_id) == (1, 2, 2)
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    [(current,)] = await rows(
        aconn,
        "SELECT source_revision FROM asset_revisions WHERE id = %s",
        asset.current_revision_id,
    )
    assert current == "rev-2"


async def test_the_same_revision_under_a_new_key_adds_no_revision(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id, key="c1"))
    await assets.apply_change(aconn, added(source_id, key="c2"))
    assert await totals(aconn, source_id) == (1, 1, 2)


async def test_concurrent_applications_of_one_change_leave_one_of_each(
    aconn: AConn, connect: Callable[[], Awaitable[AConn]]
) -> None:
    created = await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="fake")
    connections = [await connect() for _ in range(8)]
    for round_number in range(12):  # fresh assets, so each round races on the first insert
        change = added(created.id, ext=f"doc-{round_number}", key="same-key")
        results = await asyncio.gather(*(assets.apply_change(c, change) for c in connections))
        assert sum(r.applied for r in results) == 1
        assert len({(r.asset_id, r.change_id, r.revision_id) for r in results}) == 1
    assert await totals(aconn, created.id) == (12, 12, 12)


async def test_concurrent_changes_with_different_keys_all_land_on_one_asset(
    aconn: AConn, connect: Callable[[], Awaitable[AConn]]
) -> None:
    created = await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="fake")
    connections = [await connect() for _ in range(6)]
    results = await asyncio.gather(
        *(
            assets.apply_change(
                c,
                added(
                    created.id,
                    key=f"k{n}",
                    revision=RevisionInput(f"rev-{n}", content_hash=sha(f"rev-{n}")),
                ),
            )
            for n, c in enumerate(connections)
        )
    )
    assert all(r.applied for r in results)
    assert len({r.asset_id for r in results}) == 1
    assert await totals(aconn, created.id) == (1, 6, 6)
    kinds = sorted(k for k, *_ in await log(aconn, results[0].asset_id or uuid4()))
    assert kinds == ["added"] + ["changed"] * 5


async def test_concurrent_delete_and_replay_leave_one_deletion(
    aconn: AConn, source_id: UUID, connect: Callable[[], Awaitable[AConn]]
) -> None:
    await assets.apply_change(aconn, added(source_id))
    connections = [await connect() for _ in range(6)]
    delete = Change(source_id, "doc-1", "deleted", "d1")
    results = await asyncio.gather(*(assets.apply_change(c, delete) for c in connections))
    assert sum(r.applied for r in results) == 1
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is not None
    assert [k for k, *_ in await log(aconn, asset.id)].count("deleted") == 1


# --- 4. rename -------------------------------------------------------------------------------


async def test_a_rename_updates_the_path_and_keeps_the_asset_and_its_revisions(
    aconn: AConn, source_id: UUID
) -> None:
    first = await assets.apply_change(aconn, added(source_id))
    renamed = await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            "renamed",
            "c2",
            path="docs/b.md",
            revision=RevisionInput("rev-2", content_hash=sha("rev-2")),
        ),
    )
    assert (renamed.applied, renamed.kind, renamed.asset_id) == (True, "renamed", first.asset_id)
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert (asset.id, asset.path) == (first.asset_id, "docs/b.md")
    assert await log(aconn, asset.id) == [
        ("added", None, "docs/a.md"),
        ("renamed", "docs/a.md", "docs/b.md"),
    ]
    assert await totals(aconn, source_id) == (1, 2, 2)
    found = await rows(
        aconn, "SELECT source_revision FROM asset_revisions WHERE asset_id = %s", asset.id
    )
    assert {r[0] for r in found} == {"rev-1", "rev-2"}


async def test_a_new_path_on_a_changed_event_is_still_a_rename(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id))
    result = await assets.apply_change(
        aconn, Change(source_id, "doc-1", "changed", "c2", path="docs/moved.md")
    )
    assert result.kind == "renamed"


async def test_a_rename_applied_twice_logs_once(aconn: AConn, source_id: UUID) -> None:
    await assets.apply_change(aconn, added(source_id))
    rename = Change(source_id, "doc-1", "renamed", "c2", path="docs/b.md")
    await assets.apply_change(aconn, rename)
    again = await assets.apply_change(aconn, rename)
    assert again.applied is False
    assert await totals(aconn, source_id) == (1, 1, 2)


async def test_a_rename_to_the_same_path_is_a_change_not_a_rename(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id))
    result = await assets.apply_change(
        aconn, Change(source_id, "doc-1", "renamed", "c2", path="docs/a.md")
    )
    assert result.kind == "changed"


async def test_a_rename_needs_the_new_path(source_id: UUID) -> None:
    with pytest.raises(InvalidInput):
        Change(source_id, "doc-1", "renamed", "c2")


# --- 5. deletion and restore (D13) -----------------------------------------------------------


async def test_a_deletion_sets_deleted_at_and_logs_it_in_one_transaction(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id))
    result = await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d1"))
    assert (result.applied, result.kind) == (True, "deleted")
    [(deleted_at, observed_at)] = await rows(
        aconn,
        "SELECT a.deleted_at, c.observed_at FROM assets a JOIN asset_changes c "
        "ON c.asset_id = a.id WHERE a.id = %s AND c.kind = 'deleted'",
        result.asset_id,
    )
    assert isinstance(deleted_at, datetime)
    assert deleted_at == observed_at
    assert result.asset_id is not None
    assert await log(aconn, result.asset_id) == [
        ("added", None, "docs/a.md"),
        ("deleted", "docs/a.md", None),
    ]


async def test_a_deletion_keeps_the_row_its_revisions_and_its_evidence_pointer(
    aconn: AConn, source_id: UUID
) -> None:
    first = await assets.apply_change(aconn, added(source_id))
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d1"))
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert (asset.id, asset.current_revision_id) == (first.asset_id, first.revision_id)
    assert await totals(aconn, source_id) == (1, 1, 2)


async def test_a_second_deletion_under_another_key_changes_nothing(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id))
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d1"))
    before = await assets.get(aconn, source_id, "doc-1")
    again = await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d2"))
    assert (again.applied, again.kind) == (False, "ignored")
    assert await assets.get(aconn, source_id, "doc-1") == before
    assert await totals(aconn, source_id) == (1, 1, 3)  # the ignored key is logged


async def test_deleting_an_unknown_asset_records_a_tombstone(aconn: AConn, source_id: UUID) -> None:
    result = await assets.apply_change(aconn, Change(source_id, "never-seen", "deleted", "d1"))
    assert (result.applied, result.kind) == (True, "deleted")
    asset = await assets.get(aconn, source_id, "never-seen")
    assert asset is not None
    assert asset.deleted_at is not None
    assert asset.current_revision_id is None
    assert asset.path == "never-seen"  # no path was reported: the external id stands in
    assert await totals(aconn, source_id) == (1, 0, 1)


async def test_a_tombstone_keeps_the_reported_path(aconn: AConn, source_id: UUID) -> None:
    await assets.apply_change(aconn, Change(source_id, "x", "deleted", "d1", path="docs/x.md"))
    asset = await assets.get(aconn, source_id, "x")
    assert asset is not None
    assert asset.path == "docs/x.md"


async def test_a_delete_reported_before_the_add_is_not_replayed_over_it(
    aconn: AConn, source_id: UUID
) -> None:
    """Delete for an unknown asset, then the add, then a replay of the delete: it stays a no-op."""
    delete = Change(source_id, "doc-1", "deleted", "d1")
    await assets.apply_change(aconn, delete)
    back = await assets.apply_change(aconn, added(source_id))
    assert back.kind == "restored"
    replay = await assets.apply_change(aconn, delete)
    assert replay.applied is False
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is None


async def test_a_later_added_clears_the_deletion_and_logs_restored(
    aconn: AConn, source_id: UUID
) -> None:
    first = await assets.apply_change(aconn, added(source_id))
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d1"))
    back = await assets.apply_change(
        aconn,
        added(source_id, key="c3", revision=RevisionInput("rev-3", content_hash=sha("rev-3"))),
    )
    assert (back.applied, back.kind, back.asset_id) == (True, "restored", first.asset_id)
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is None
    assert asset.id == first.asset_id
    assert [k for k, *_ in await log(aconn, asset.id)] == ["added", "deleted", "restored"]
    assert await totals(aconn, source_id) == (1, 2, 3)  # still one asset, history kept


@pytest.mark.parametrize("kind", ["changed", "renamed"])
async def test_a_stale_event_on_a_deleted_asset_does_not_resurrect_it(
    aconn: AConn, source_id: UUID, kind: str
) -> None:
    await assets.apply_change(aconn, added(source_id))
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d1"))
    before = await assets.get(aconn, source_id, "doc-1")
    stale = await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            kind,
            "stale",
            path="docs/other.md",
            title="Stale",
            revision=RevisionInput("rev-0", content_hash=sha("rev-0")),
        ),
    )
    assert (stale.applied, stale.kind, stale.revision_id) == (False, "ignored", None)
    assert await assets.get(aconn, source_id, "doc-1") == before  # still deleted, untouched
    assert before is not None
    assert before.deleted_at is not None
    assert await totals(aconn, source_id) == (1, 1, 3)  # the stale revision was not recorded
    assert [k for k, *_ in await log(aconn, before.id)] == ["added", "deleted", "ignored"]


async def test_a_stale_event_is_ignored_for_good_and_added_restores(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id))
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d1"))
    stale = Change(source_id, "doc-1", "changed", "stale")
    await assets.apply_change(aconn, stale)
    back = await assets.apply_change(aconn, added(source_id, key="c3"))
    assert back.kind == "restored"
    replay = await assets.apply_change(aconn, stale)  # after the restore: still a no-op
    assert (replay.applied, replay.kind) == (False, "ignored")
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is None
    assert await totals(aconn, source_id) == (1, 1, 4)


async def test_a_replayed_ignored_deletion_does_not_delete_the_restored_asset(
    aconn: AConn, source_id: UUID
) -> None:
    """delete k2 applied, delete k3 ignored (already deleted), add k4 restores, replay of k3."""
    await assets.apply_change(aconn, added(source_id))
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "k2"))
    second = Change(source_id, "doc-1", "deleted", "k3")
    assert (await assets.apply_change(aconn, second)).kind == "ignored"
    await assets.apply_change(aconn, added(source_id, key="k4"))
    replay = await assets.apply_change(aconn, second)
    assert replay.applied is False
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is None


async def test_concurrent_stale_events_on_a_deleted_asset_log_each_key_once(
    aconn: AConn, source_id: UUID, connect: Callable[[], Awaitable[AConn]]
) -> None:
    await assets.apply_change(aconn, added(source_id))
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d1"))
    connections = [await connect() for _ in range(6)]
    stale = Change(source_id, "doc-1", "changed", "same-stale-key")
    results = await asyncio.gather(*(assets.apply_change(c, stale) for c in connections))
    assert len({r.change_id for r in results}) == 1
    assert {r.kind for r in results} == {"ignored"}
    assert await totals(aconn, source_id) == (1, 1, 3)
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is not None


async def test_concurrent_replays_of_a_delete_around_a_restore_never_delete_again(
    aconn: AConn, source_id: UUID, connect: Callable[[], Awaitable[AConn]]
) -> None:
    await assets.apply_change(aconn, added(source_id))
    delete = Change(source_id, "doc-1", "deleted", "d1")
    await assets.apply_change(aconn, delete)
    await assets.apply_change(aconn, added(source_id, key="c3"))
    connections = [await connect() for _ in range(6)]
    results = await asyncio.gather(*(assets.apply_change(c, delete) for c in connections))
    assert not any(r.applied for r in results)
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is None


async def test_concurrent_unknown_deletes_create_one_tombstone(
    aconn: AConn, source_id: UUID, connect: Callable[[], Awaitable[AConn]]
) -> None:
    connections = [await connect() for _ in range(6)]
    delete = Change(source_id, "ghost", "deleted", "d1")
    results = await asyncio.gather(*(assets.apply_change(c, delete) for c in connections))
    assert sum(r.applied for r in results) == 1
    assert await totals(aconn, source_id) == (1, 0, 1)


async def test_restoring_under_a_new_path_logs_both_paths(aconn: AConn, source_id: UUID) -> None:
    await assets.apply_change(aconn, added(source_id))
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "d1"))
    back = await assets.apply_change(aconn, added(source_id, key="c3", path="docs/new.md"))
    assert back.asset_id is not None
    assert (await log(aconn, back.asset_id))[-1] == ("restored", "docs/a.md", "docs/new.md")


async def test_a_replayed_deletion_does_not_delete_a_restored_asset_again(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id))
    delete = Change(source_id, "doc-1", "deleted", "d1")
    await assets.apply_change(aconn, delete)
    await assets.apply_change(aconn, added(source_id, key="c3"))
    again = await assets.apply_change(aconn, delete)
    assert again.applied is False
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is None


async def test_a_deletion_carries_no_other_changes(aconn: AConn, source_id: UUID) -> None:
    await assets.apply_change(aconn, added(source_id, title="Keep"))
    await assets.apply_change(
        aconn, Change(source_id, "doc-1", "deleted", "d1", path="elsewhere", title="Changed")
    )
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert (asset.path, asset.title) == ("docs/a.md", "Keep")


# --- input validation ------------------------------------------------------------------------


async def test_a_new_asset_needs_a_path(aconn: AConn, source_id: UUID) -> None:
    with pytest.raises(InvalidInput):
        await assets.apply_change(aconn, Change(source_id, "doc-1", "changed", "c1"))
    assert await totals(aconn, source_id) == (0, 0, 0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"kind": "moved"},
        {"kind": "restored"},
        {"external_id": " "},
        {"change_key": ""},
        {"path": "  "},
    ],
)
async def test_invalid_changes_are_refused(source_id: UUID, kwargs: dict[str, Any]) -> None:
    base: dict[str, Any] = {
        "source_id": source_id,
        "external_id": "doc-1",
        "kind": "added",
        "change_key": "c1",
        "path": "p",
    }
    with pytest.raises(InvalidInput):
        Change(**{**base, **kwargs})


async def test_a_deletion_with_a_revision_is_refused(source_id: UUID) -> None:
    with pytest.raises(InvalidInput):
        Change(source_id, "d", "deleted", "k", revision=RevisionInput("r", content_hash=sha("r")))


async def test_a_source_revision_must_match_the_revision(source_id: UUID) -> None:
    with pytest.raises(InvalidInput):
        Change(
            source_id,
            "d",
            "added",
            "k",
            path="p",
            source_revision="other",
            revision=RevisionInput("r", content_hash=sha("r")),
        )


async def test_a_deletion_can_name_the_source_revision_that_deleted_it(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id))
    result = await assets.apply_change(
        aconn, Change(source_id, "doc-1", "deleted", "d1", source_revision="rev-9")
    )
    assert await rows(
        aconn, "SELECT source_revision FROM asset_changes WHERE id = %s", result.change_id
    ) == [("rev-9",)]


async def test_an_unknown_source_is_refused(aconn: AConn) -> None:
    with pytest.raises(CatalogError) as info:
        await assets.apply_change(aconn, added(uuid4()))
    # The wrapper (M02-5 amendment M01-9 8) hides the driver's text, which echoes the row.
    assert str(info.value) == "the database rejected the change"
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


async def test_a_collection_of_another_source_is_refused_and_nothing_is_written(
    aconn: AConn, source_id: UUID
) -> None:
    other = await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="fake")
    foreign = await sources.upsert_collection(aconn, other.id, "c", "C")
    with pytest.raises(CatalogError):
        await assets.apply_change(aconn, added(source_id, collection_id=foreign.id))
    assert await totals(aconn, source_id) == (0, 0, 0)


async def test_error_messages_carry_no_path_or_key(aconn: AConn, source_id: UUID) -> None:
    secret_path = "sentinel/restricted/plan.md"
    with pytest.raises(InvalidInput) as info:
        Change(source_id, "sentinel-external", "renamed", "sentinel-key")
    with pytest.raises(InvalidInput) as info2:
        await assets.apply_change(
            aconn, Change(source_id, "sentinel-external", "changed", "sentinel-key")
        )
    for error in (info.value, info2.value):
        assert "sentinel" not in str(error) + repr(error)
    del secret_path


# --- revisions -------------------------------------------------------------------------------


async def test_a_failed_revision_has_no_hash_and_becomes_fetched_on_retry(
    aconn: AConn, source_id: UUID
) -> None:
    failed = RevisionInput("rev-1", crawl_status="failed", reason="ConnectorError")
    first = await assets.apply_change(aconn, added(source_id, key="c1", revision=failed))
    assert await rows(
        aconn,
        "SELECT crawl_status, content_hash FROM asset_revisions WHERE id = %s",
        first.revision_id,
    ) == [("failed", None)]
    retry = await assets.apply_change(aconn, added(source_id, key="c2"))  # rev-1 now fetched
    assert retry.revision_id == first.revision_id
    assert await rows(
        aconn,
        "SELECT crawl_status, content_hash FROM asset_revisions WHERE id = %s",
        first.revision_id,
    ) == [("fetched", sha("rev-1"))]
    assert await totals(aconn, source_id) == (1, 1, 2)


@pytest.mark.parametrize("status", ["failed", "denied", "skipped"])
async def test_every_crawl_status_is_recorded_and_is_the_current_revision(
    aconn: AConn, source_id: UUID, status: str
) -> None:
    result = await assets.apply_change(
        aconn, added(source_id, revision=RevisionInput("rev-1", crawl_status=status, reason="code"))
    )
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.current_revision_id == result.revision_id
    assert (
        await count(
            aconn,
            "SELECT count(*) FROM asset_revisions WHERE id = %s AND crawl_status = %s",
            result.revision_id,
            status,
        )
        == 1
    )


async def test_a_fetched_revision_is_not_downgraded_by_a_later_failure(
    aconn: AConn, source_id: UUID
) -> None:
    first = await assets.apply_change(aconn, added(source_id))
    await assets.apply_change(
        aconn,
        added(
            source_id, key="c2", revision=RevisionInput("rev-1", crawl_status="failed", reason="x")
        ),
    )
    assert await rows(
        aconn,
        "SELECT crawl_status, content_hash FROM asset_revisions WHERE id = %s",
        first.revision_id,
    ) == [("fetched", sha("rev-1"))]


async def test_a_fetched_revision_seen_again_with_another_hash_is_a_conflict(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, added(source_id))
    other = RevisionInput("rev-1", content_hash=sha("different"))
    with pytest.raises(RevisionConflict) as info:
        await assets.apply_change(
            aconn,
            Change(source_id, "doc-1", "renamed", "c2", path="docs/b.md", revision=other),
        )
    assert sha("different") not in str(info.value)
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.path == "docs/a.md"
    assert await totals(aconn, source_id) == (1, 1, 1)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"content_hash": None},
        {"content_hash": "ABC"},
        {"content_hash": sha("x").upper()},
        {"crawl_status": "failed", "content_hash": sha("x")},
        {"crawl_status": "unknown"},
        {"source_revision": " "},
    ],
)
def test_invalid_revisions_are_refused(kwargs: dict[str, Any]) -> None:
    base: dict[str, Any] = {"source_revision": "r", "content_hash": sha("r")}
    with pytest.raises(InvalidInput):
        RevisionInput(**{**base, **kwargs})


def test_a_naive_fetched_at_is_refused() -> None:
    with pytest.raises(InvalidInput):
        RevisionInput("r", content_hash=sha("r"), fetched_at=datetime(2026, 1, 1))


# --- atomicity: the transaction around every change ------------------------------------------

_FAIL_ON_LOG = """
CREATE FUNCTION fail_on_log() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.kind = ANY (TG_ARGV) THEN RAISE EXCEPTION 'log row refused'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER fail_on_log BEFORE INSERT ON asset_changes
    FOR EACH ROW EXECUTE FUNCTION fail_on_log('deleted', 'renamed', 'restored');
"""


@pytest.fixture
async def failing_log(own_database_url: str) -> Any:
    """A database whose change log refuses deleted, renamed and restored rows."""
    async with await psycopg.AsyncConnection.connect(own_database_url, autocommit=True) as conn:
        await conn.execute(_FAIL_ON_LOG.encode())
        created = await sources.upsert(conn, name="s", connector_type="fake")
        await assets.apply_change(conn, added(created.id))
        yield conn, created.id


async def test_a_deletion_whose_log_row_fails_leaves_the_asset_live(failing_log: Any) -> None:
    conn, source_id = failing_log
    with pytest.raises(psycopg.errors.RaiseException):
        await assets.apply_change(conn, Change(source_id, "doc-1", "deleted", "d1"))
    asset = await assets.get(conn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is None
    assert await count(conn, "SELECT count(*) FROM asset_changes") == 1


async def test_a_rename_whose_log_row_fails_keeps_the_old_path_and_adds_no_revision(
    failing_log: Any,
) -> None:
    conn, source_id = failing_log
    rename = Change(
        source_id,
        "doc-1",
        "renamed",
        "c2",
        path="docs/b.md",
        revision=RevisionInput("rev-2", content_hash=sha("rev-2")),
    )
    with pytest.raises(psycopg.errors.RaiseException):
        await assets.apply_change(conn, rename)
    asset = await assets.get(conn, source_id, "doc-1")
    assert asset is not None
    assert asset.path == "docs/a.md"
    assert await count(conn, "SELECT count(*) FROM asset_revisions") == 1


async def test_a_restore_whose_log_row_fails_leaves_the_asset_deleted(failing_log: Any) -> None:
    conn, source_id = failing_log
    await conn.execute(b"ALTER TABLE asset_changes DISABLE TRIGGER fail_on_log")
    await assets.apply_change(conn, Change(source_id, "doc-1", "deleted", "d1"))
    await conn.execute(b"ALTER TABLE asset_changes ENABLE TRIGGER fail_on_log")
    with pytest.raises(psycopg.errors.RaiseException):
        await assets.apply_change(conn, added(source_id, key="c3"))
    asset = await assets.get(conn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is not None


async def test_a_change_inside_the_callers_transaction_is_rolled_back_with_it(
    aconn: AConn, source_id: UUID
) -> None:
    async def work() -> None:
        async with aconn.transaction():
            await assets.apply_change(aconn, added(source_id))
            raise RuntimeError("caller fails after the change")

    with pytest.raises(RuntimeError):
        await work()
    assert await totals(aconn, source_id) == (0, 0, 0)
