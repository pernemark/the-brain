"""``brain.core.catalog.stall_list`` (``docs/work/M13-20.md`` decision 1): which stalls are given,
in which order, and what of them. The pages of a thousand are in ``tests/operations``. Real
PostgreSQL, synthetic data."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import fields
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core.catalog import stall_list
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.stall_list import MAX_STALLS, stalls
from tests.core.catalog.removal_support import AConn, one, open_connections

pytestmark = pytest.mark.anyio


@pytest.fixture
async def conn(own_database_url: str) -> AsyncIterator[AConn]:
    async with open_connections(own_database_url, 1) as (opened,):
        yield opened


async def source(conn: AConn, name: str) -> UUID:
    (found,) = await one(
        conn, "INSERT INTO sources (name, connector_type) VALUES (%s, 'fake') RETURNING id", name
    )
    return UUID(str(found))


async def stalled(conn: AConn, source_id: UUID, *, crawl: str = "fetched") -> tuple[UUID, UUID]:
    (asset,) = await one(
        conn,
        "INSERT INTO assets (source_id, external_id, path, title) "
        "VALUES (%s, %s, 'canary', 'canary') RETURNING id",
        source_id,
        uuid4().hex,
    )
    good = crawl == "fetched"
    (revision,) = await one(
        conn,
        "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status, "
        "reason) VALUES (%s, 'r', %s, %s, %s) RETURNING id",
        *(asset, "ab" * 32 if good else None, crawl, None if good else "Broke"),
    )
    await conn.execute(
        "UPDATE assets SET current_revision_id = %s WHERE id = %s", (revision, asset)
    )
    await conn.execute(
        "INSERT INTO extraction_stalls (revision_id, asset_id, selection, reason, attempts, "
        "first_at, last_at) VALUES (%s, %s, 's', 'blob_damaged', 3, now(), now())",
        (revision, asset),
    )
    return asset, revision


async def test_only_what_waits_now_in_the_order_of_the_revisions(conn: AConn) -> None:
    ids = [await source(conn, name) for name in ("a", "b")]
    kept = [(each, (await stalled(conn, each))[1]) for each in ids * 3]
    deleted, _ = await stalled(conn, ids[0])
    await conn.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", (deleted,))
    older, _ = await stalled(conn, ids[0])
    await conn.execute("UPDATE assets SET current_revision_id = NULL WHERE id = %s", (older,))
    await stalled(conn, ids[0], crawl="failed")
    kept.sort(key=lambda each: each[1])

    found = await stalls(conn, limit=MAX_STALLS)
    assert [(each.source_id, each.revision_id) for each in found] == kept
    assert {(each.source_name, each.reason, each.extractor, each.attempts) for each in found} == {
        (name, "blob_damaged", None, 3) for name in ("a", "b")
    }
    of_one = await stalls(conn, source_id=ids[1], limit=2)
    own = [revision for each, revision in kept if each == ids[1]]
    assert [each.revision_id for each in of_one] == own[:2]
    rest = await stalls(conn, source_id=ids[1], after=own[1], limit=2)
    assert [each.revision_id for each in rest] == own[2:]
    assert await stalls(conn, source_id=uuid4(), limit=1) == []
    assert repr(found[0]) == "<Stall>"


async def test_nothing_of_the_item_is_given(conn: AConn) -> None:
    await stalled(conn, await source(conn, "a"))
    assert [each.name for each in fields(stall_list.Stall)] == [
        *("source_id", "source_name", "revision_id", "reason", "extractor", "attempts"),
        *("first_at", "last_at"),
    ]
    (found,) = await stalls(conn, limit=1)
    assert "canary" not in str([getattr(found, each.name) for each in fields(found)])


@pytest.mark.parametrize("limit", [0, -1, MAX_STALLS + 1, True, 1.0, "1", None])
async def test_a_number_that_is_none(conn: AConn, limit: Any) -> None:
    with pytest.raises(InvalidInput):
        await stalls(conn, limit=limit)
