"""M12-13 criteria 8 and 9 (the counts): ``coverage.counts`` says which collections are retired.
Synthetic data only (``tests/core/retired_support.py``: ``hold-src`` and ``other-src``, made-up
collections and items); real PostgreSQL. The direct SQL writes are on a database of its own."""

from __future__ import annotations

import dataclasses
from uuid import UUID

import pytest

from brain.core import coverage
from brain.core.coverage import CollectionCounts
from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.retired_support import A1, HoldRig, hold_rig

pytestmark = pytest.mark.anyio


async def counted(hold: HoldRig) -> dict[UUID | None, CollectionCounts]:
    async with await hold.connect() as conn:
        found = await coverage.counts(conn, hold.rig.source_id)
    assert found[0].collection_id is None  # no collection first
    return {c.collection_id: c for c in found}


def as_live(found: dict[UUID | None, CollectionCounts]) -> dict[UUID | None, CollectionCounts]:
    return {key: dataclasses.replace(c, retired=False) for key, c in found.items()}


async def test_counts_show_retired(engine_url: str) -> None:
    async with hold_rig(engine_url) as hold:
        a, b = await hold.collection_id("A"), await hold.collection_id("B")
        live = await counted(hold)
        assert {key: c.retired for key, c in live.items()} == {None: False, a: False, b: False}
        assert {key: c.total for key, c in live.items()} == {None: 1, a: 2, b: 2}
        await hold.retire()
        for _ in range(2):  # before and after a sync
            found = await counted(hold)
            assert {k: c.retired for k, c in found.items()} == {None: False, a: True, b: False}
            assert as_live(found) == live  # still counted (D9)
            hold.edit(A1)
            await hold.rig.sync()
        async with await hold.connect() as conn:  # the other source's A is its own row
            [other] = await coverage.counts(conn, hold.other.source_id)
        assert other.retired is False
        await hold.reinstate()
        assert await counted(hold) == live


async def test_counts_missing_row_reads_retired(empty_database_url: str) -> None:
    upgrade(MIGRATIONS, empty_database_url)
    async with hold_rig(empty_database_url) as hold:
        a, b = await hold.collection_id("A"), await hold.collection_id("B")
        live = await counted(hold)
        await hold.rig.rows("ALTER TABLE assets DROP CONSTRAINT assets_collection_fk")
        await hold.rig.rows(
            "ALTER TABLE coverage_items DROP CONSTRAINT coverage_items_collection_fk"
        )
        await hold.rig.rows("DELETE FROM collections WHERE id = %s", a)
        found = await counted(hold)
        assert {key: c.retired for key, c in found.items()} == {None: False, a: True, b: False}
        assert as_live(found) == live
