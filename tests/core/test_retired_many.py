"""The retired-collection check of the items a reconcile no longer reads after a rate limit is one
query per slice (``docs/work/M05-21.md`` decision 5, criterion 5).

Real PostgreSQL; synthetic data only. The mutation a test turns red on is in its docstring.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from itertools import product
from typing import Any

import pytest

from brain.core.catalog import retired_reads
from brain.core.catalog.retired_reads import HELD, HIDDEN
from brain.core.connector_api import Change
from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.limit_support import ALL, SourceLimit, batch_size, limited_reconcile
from tests.core.retired_support import HoldRig, hold_rig

pytestmark = pytest.mark.anyio

STORED = ("live", "retired", "missing", "none")
NAMED = ("live", "retired", "missing", None)
ASSETS = ("live", "deleted")


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


def expected(stored: str | None, asset: str, named: str | None) -> str | None:
    if stored in ("retired", "missing"):
        return HELD
    if named == "retired":
        return HIDDEN if asset == "live" else HELD
    return None


async def test_many_items_get_the_answers_of_one(empty_database_url: str) -> None:
    """Mutations: use the answer of one item for another; leave the source out of a join."""
    upgrade(MIGRATIONS, empty_database_url)  # a database of its own: a constraint goes
    async with hold_rig(empty_database_url) as hold:
        await compare(hold)


async def compare(hold: HoldRig) -> None:
    backend = hold.rig.backend
    for name in ("live", "retired", "missing"):
        backend.collection(name, name)
        hold.other.backend.collection(name, name)
    rows: dict[str, tuple[str | None, str]] = {"never-stored": (None, "unknown")}
    for stored, asset in product(STORED, ASSETS):
        item = f"{stored}-{asset}"
        hold.add(item, None if stored == "none" else stored, "g")
        rows[item] = (stored, asset)
    await hold.rig.sync()
    await hold.report(
        *(
            Change("deleted", item, f"k-{item}")
            for item, (_, asset) in rows.items()
            if asset == "deleted"
        )
    )
    await hold.retire("retired")
    async with await hold.connect() as conn:
        await conn.execute("ALTER TABLE assets DROP CONSTRAINT assets_collection_fk")
        await conn.execute(
            "ALTER TABLE coverage_items DROP CONSTRAINT coverage_items_collection_fk"
        )
        await conn.execute("DELETE FROM collections WHERE external_id = 'missing'")
        asked = [(item, named) for named, item in product(NAMED, rows)]
        many = await retired_reads.holds_of(conn, hold.rig.source_id, asked)
        for (item, named), found in zip(asked, many, strict=True):
            assert found == expected(*rows[item], named), (item, named)
            for lock in (False, True):
                one = await retired_reads.hold_of(conn, hold.rig.source_id, item, named, lock=lock)
                assert one == found, (item, named)
        assert {HELD, HIDDEN, None} == set(many)
        assert await retired_reads.holds_of(conn, hold.rig.source_id, []) == []
        # the same ids at another source, which retired nothing
        assert set(await retired_reads.holds_of(conn, hold.other.source_id, asked)) == {None}


async def test_the_rest_of_a_slice_is_asked_at_once(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fifty listed items, the limit at the first. Mutations: ask per item after the limit; skip
    the check there."""
    backend = hold.rig.backend
    backend.items.clear()
    items = [f"n{n:02}-LIVE-CANARY-{n}" for n in range(49)]
    for item in items:
        hold.add(item, "B", "g")
    moved = "moved-LIVE-CANARY-99"
    hold.add(moved, "B", "public")
    await hold.rig.sync()
    await hold.retire("A")
    hold.relist(moved, "A")
    batch_size(hold, 10)
    asked: list[Any] = []
    one, many = retired_reads.hold_of, retired_reads.holds_of

    async def counted_one(conn: Any, *args: Any, lock: bool) -> Any:
        if not lock:
            asked.append(conn)
        return await one(conn, *args, lock=lock)

    async def counted_many(conn: Any, *args: Any) -> Any:
        asked.append(conn)
        return await many(conn, *args)

    monkeypatch.setattr(retired_reads, "hold_of", counted_one)
    monkeypatch.setattr(retired_reads, "holds_of", counted_many)
    limit = SourceLimit(hold)
    limit.reset(("permissions", items[0]))
    before = await hold.contents(items)

    counts = await limited_reconcile(hold, "r1")
    assert len(asked) == 6
    assert limit.late == []
    assert (counts["left_out"], counts["retired"]) == (49, 1)
    assert await hold.seen_by(moved) == []
    assert await hold.contents(items) == before
    assert await hold.seen_by(items[-1]) == ALL
