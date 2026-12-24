"""``gap_counts`` (M12-3 decisions 3 and 5) on real PostgreSQL: the counts, the reasons as
codes, the latest finished pass, and nothing of an item. Synthetic data only."""

from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.catalog import gap_counts, sources
from brain.core.catalog.gap_counts import (
    OTHER,
    CollectionGaps,
    FinishedPass,
    ReasonCount,
    SourceGaps,
    Unreadable,
    read,
)
from brain.core.coverage import CollectionCounts, counts

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[object]
AT = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


async def item(
    conn: AConn,
    source_id: UUID,
    state: str | None,
    reason: str | None = None,
    *,
    collection_id: UUID | None = None,
    deleted: bool = False,
) -> None:
    cursor = await conn.execute(
        "INSERT INTO assets (source_id, collection_id, external_id, path, deleted_at) "
        "VALUES (%s, %s, %s, 'LEAK-CANARY-path', %s) RETURNING id",
        (source_id, collection_id, f"LEAK-CANARY-{uuid4()}", AT if deleted else None),
    )
    row = await cursor.fetchone()
    assert isinstance(row, tuple)
    if state is not None:
        await conn.execute(
            "INSERT INTO coverage_items (asset_id, source_id, state, reason, updated_at) "
            "VALUES (%s, %s, %s, %s, %s)",
            (row[0], source_id, state, reason, AT),
        )


async def test_every_field(aconn: AConn, source_id: UUID) -> None:
    held = await sources.upsert_collection(aconn, source_id, "ext", "Name")
    await sources.upsert_collection(aconn, source_id, "empty", "Holds nothing")
    for state, reason in (
        ("indexed", None),
        ("stale", "newer_revision"),
        ("stale", None),  # the table allows it: counted, so that the sum stays exact
        ("failed", "Broke"),
        ("failed", "Broke"),
        ("failed", "has space"),
        ("failed", "x" * 101),
        ("denied", "denied"),
        ("skipped", OTHER),
        ("skipped", "LEAK-CANARY"),
        (None, None),
    ):
        # The state row holds no collection: the group is the item's own.
        await item(aconn, source_id, state, reason, collection_id=held.id)
    await item(aconn, source_id, "failed", "Broke")
    await item(aconn, source_id, "failed", "Gone", collection_id=held.id, deleted=True)
    other = await sources.upsert(aconn, name=f"other-{uuid4()}", connector_type="fake")
    await item(aconn, other.id, "failed", "Elsewhere")
    await aconn.execute(
        "INSERT INTO coverage_sources (source_id, partial, finished_at) VALUES (%s, true, %s)",
        (source_id, AT),
    )

    found = await read(aconn, source_id)
    none = CollectionCounts(None, 0, 0, 0, 0, 0, 1, 1, False)
    named = CollectionCounts(held.id, 0, 1, 2, 1, 2, 4, 11, False)
    assert found == SourceGaps(
        source_id,
        FinishedPass(AT, partial=True),
        (
            CollectionGaps(None, None, none, (ReasonCount("failed", "Broke", 1),), Unreadable()),
            CollectionGaps(
                "ext",
                "Name",
                named,
                (
                    ReasonCount("denied", "denied", 1),
                    ReasonCount("failed", "Broke", 2),
                    ReasonCount("failed", OTHER, 2),
                    ReasonCount("skipped", OTHER, 2),
                    ReasonCount("stale", "newer_revision", 1),
                    ReasonCount("stale", OTHER, 1),
                ),
                Unreadable(),  # no item here has a revision
            ),
        ),
    )
    assert [each.counts for each in found.collections] == await counts(aconn, source_id)
    assert repr(found) == f"<SourceGaps {source_id}>"
    assert repr(found.collections[1]) == f"<CollectionGaps {held.id}>"


async def test_an_unknown_source_has_nothing(aconn: AConn) -> None:
    unknown = uuid4()
    assert await read(aconn, unknown) == SourceGaps(unknown, None, ())


def test_the_answer_has_no_field_for_an_item_and_no_name_the_counts_rule_bars() -> None:
    assert {each.name for each in fields(CollectionGaps)} == {
        "external_id",
        "name",
        "counts",
        "reasons",
        "unreadable",
    }
    assert {each.name for each in fields(Unreadable)} == {"unknown", "error", "missing"}
    assert {each.name for each in fields(SourceGaps)} == {"source_id", "last_pass", "collections"}
    assert not [name for name in vars(gap_counts) if "coverage" in name.lower()]
