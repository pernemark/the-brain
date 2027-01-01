"""``catalog.failures.record_failed`` (M02-5 amendments M01-9 8a, M02-8 5): an item that could not
be recorded as reported still gets an asset, a failed revision and a ``failed`` log row."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core.catalog import assets, failures, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.errors import CatalogError, InvalidInput
from brain.core.catalog.revisions import RevisionInput
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import sha

pytestmark = pytest.mark.anyio


async def row(aconn: AConn, query: str, *params: Any) -> tuple[Any, ...] | None:
    cursor = await aconn.execute(query.encode(), params)
    found = await cursor.fetchone()
    return None if found is None else tuple(found)


async def rows(aconn: AConn, query: str, *params: Any) -> list[tuple[Any, ...]]:
    cursor = await aconn.execute(query.encode(), params)
    return [tuple(r) for r in await cursor.fetchall()]


async def test_a_new_item_gets_its_asset_a_failed_revision_and_a_failed_log_row(
    aconn: AConn, source_id: UUID
) -> None:
    collection = await sources.upsert_collection(aconn, source_id, "c1", "Docs")
    result = await failures.record_failed(
        aconn,
        source_id,
        "doc-1",
        "k1",
        path="docs/a.md",
        reason="InvalidInput",
        collection_id=collection.id,
        title="Doc one",
        source_revision="rev-1",
    )
    assert result.logged
    assert not result.asset_deleted
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert (asset.path, asset.title, asset.canonical_url) == ("docs/a.md", "Doc one", None)
    assert asset.collection_id == collection.id
    assert asset.deleted_at is None
    revision = await row(
        aconn,
        "SELECT id, crawl_status, reason, content_hash FROM asset_revisions WHERE asset_id = %s",
        asset.id,
    )
    assert revision is not None
    assert revision[1:] == ("failed", "InvalidInput", None)
    assert asset.current_revision_id == revision[0]
    assert await rows(
        aconn,
        "SELECT kind, source_revision, change_key FROM asset_changes WHERE asset_id = %s",
        asset.id,
    ) == [("failed", "rev-1", "k1")]
    assert await row(aconn, "SELECT current_evidence_id FROM assets WHERE id = %s", asset.id) == (
        None,
    )  # the failure record writes no evidence: the engine records `error` itself


async def test_an_existing_asset_takes_no_title_from_a_failure_record(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            "added",
            "c1",
            path="docs/a.md",
            title="Kept",
            canonical_url="https://example.invalid/kept",
            revision=RevisionInput("rev-1", content_hash=sha("1")),
        ),
    )
    await failures.record_failed(
        aconn, source_id, "doc-1", "k2", path="docs/other.md", title="Lost", reason="x",
        source_revision="rev-2",
    )  # fmt: skip
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    # the failed revision takes the text's place: no title or link of the other one beside it
    # (``docs/work/M12-118.md`` decision 8)
    assert (asset.path, asset.title, asset.canonical_url) == ("docs/a.md", None, None)


async def test_a_failure_that_moves_no_revision_keeps_title_and_url(
    aconn: AConn, source_id: UUID
) -> None:
    added = Change(
        source_id,
        "doc-1",
        "added",
        "c1",
        path="docs/a.md",
        title="Kept",
        canonical_url="https://example.invalid/kept",
        revision=RevisionInput("rev-1", content_hash=sha("1")),
    )
    await assets.apply_change(aconn, added)
    await failures.record_failed(
        aconn, source_id, "doc-1", "k2", path="docs/other.md", title="Lost", reason="x"
    )
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert (asset.path, asset.title, asset.canonical_url) == (
        "docs/a.md",
        "Kept",
        "https://example.invalid/kept",
    )


async def test_a_revision_already_fetched_is_not_downgraded(aconn: AConn, source_id: UUID) -> None:
    applied = await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            "added",
            "c1",
            path="docs/a.md",
            revision=RevisionInput("rev-1", content_hash=sha("1")),
        ),
    )
    await failures.record_failed(
        aconn, source_id, "doc-1", "k2", path="docs/a.md", reason="x", source_revision="rev-1"
    )
    assert await rows(
        aconn,
        "SELECT crawl_status, reason, content_hash FROM asset_revisions WHERE asset_id = %s",
        applied.asset_id,
    ) == [("fetched", None, sha("1"))]
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.current_revision_id == applied.revision_id
    assert await row(
        aconn, "SELECT count(*) FROM asset_changes WHERE kind = 'failed' AND asset_id = %s",
        applied.asset_id,
    ) == (1,)  # fmt: skip


async def test_an_earlier_denied_revision_becomes_failed_with_the_new_reason(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(
        aconn,
        Change(
            source_id,
            "doc-1",
            "added",
            "c1",
            path="docs/a.md",
            revision=RevisionInput("rev-1", crawl_status="denied", reason="denied"),
        ),
    )
    await failures.record_failed(
        aconn, source_id, "doc-1", "k2", path="docs/a.md", reason="RevisionConflict",
        source_revision="rev-1",
    )  # fmt: skip
    assert await rows(
        aconn,
        "SELECT crawl_status, reason FROM asset_revisions r JOIN assets a ON a.id = r.asset_id "
        "WHERE a.source_id = %s",
        source_id,
    ) == [("failed", "RevisionConflict")]


async def test_without_a_source_revision_only_the_log_row_is_written(
    aconn: AConn, source_id: UUID
) -> None:
    result = await failures.record_failed(
        aconn, source_id, "doc-1", "k1", path="docs/a.md", reason="CatalogError"
    )
    assert result.logged
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.current_revision_id is None
    assert await row(
        aconn, "SELECT count(*) FROM asset_revisions WHERE asset_id = %s", asset.id
    ) == (0,)
    assert await rows(
        aconn, "SELECT kind, source_revision FROM asset_changes WHERE asset_id = %s", asset.id
    ) == [("failed", None)]


async def test_a_deleted_asset_gets_only_the_log_row_and_stays_deleted(
    aconn: AConn, source_id: UUID
) -> None:
    await assets.apply_change(aconn, Change(source_id, "doc-1", "deleted", "k0"))  # a tombstone
    result = await failures.record_failed(
        aconn, source_id, "doc-1", "k1", path="docs/a.md", reason="x", source_revision="rev-1"
    )
    assert result.asset_deleted
    assert result.logged
    asset = await assets.get(aconn, source_id, "doc-1")
    assert asset is not None
    assert asset.deleted_at is not None
    assert asset.current_revision_id is None
    assert await row(
        aconn, "SELECT count(*) FROM asset_revisions WHERE asset_id = %s", asset.id
    ) == (0,)
    assert await rows(
        aconn, "SELECT kind FROM asset_changes WHERE asset_id = %s ORDER BY kind", asset.id
    ) == [("deleted",), ("failed",)]


async def test_a_replayed_key_writes_nothing_again(aconn: AConn, source_id: UUID) -> None:
    first = await failures.record_failed(
        aconn, source_id, "doc-1", "k1", path="docs/a.md", reason="First", source_revision="rev-1"
    )
    again = await failures.record_failed(
        aconn, source_id, "doc-1", "k1", path="docs/a.md", reason="Second", source_revision="rev-1"
    )
    assert first.logged
    assert not again.logged
    assert again.asset_id == first.asset_id
    assert await rows(
        aconn, "SELECT kind FROM asset_changes WHERE asset_id = %s", first.asset_id
    ) == [("failed",)]
    assert await rows(
        aconn, "SELECT reason FROM asset_revisions WHERE asset_id = %s", first.asset_id
    ) == [("First",)]


async def test_a_collection_of_another_source_is_a_fixed_text_catalog_error(
    aconn: AConn, source_id: UUID
) -> None:
    other = await sources.upsert(aconn, name=f"s-{uuid4()}", connector_type="fake")
    foreign = await sources.upsert_collection(aconn, other.id, "c", "C")
    with pytest.raises(CatalogError) as info:
        await failures.record_failed(
            aconn, source_id, "doc-1", "k1", path="docs/a.md", reason="x",
            collection_id=foreign.id,
        )  # fmt: skip
    assert str(info.value) == "the database rejected the failure record"
    assert await assets.get(aconn, source_id, "doc-1") is None  # the savepoint rolled back


@pytest.mark.parametrize("bad", [{"path": " "}, {"external_id": ""}, {"change_key": " "}])
async def test_blank_arguments_are_refused(
    aconn: AConn, source_id: UUID, bad: dict[str, str]
) -> None:
    arguments = {"external_id": "doc-1", "change_key": "k1", "path": "docs/a.md"} | bad
    with pytest.raises(InvalidInput):
        await failures.record_failed(
            aconn,
            source_id,
            arguments["external_id"],
            arguments["change_key"],
            path=arguments["path"],
            reason="x",
        )


async def test_a_reason_the_catalog_refuses_is_a_fixed_text_error(
    aconn: AConn, source_id: UUID
) -> None:
    with pytest.raises(InvalidInput):
        await failures.record_failed(
            aconn, source_id, "doc-1", "k1", path="docs/a.md", reason="", source_revision="rev-1"
        )
    assert await assets.get(aconn, source_id, "doc-1") is None
