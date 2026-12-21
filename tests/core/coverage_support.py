"""Reads and invariants for the coverage tests (M02-6). Real PostgreSQL through the rig; synthetic
data only."""

from __future__ import annotations

from tests.core.engine_support import Rig

SIX = ("discovered", "indexed", "stale", "denied", "skipped", "failed")

State = tuple[str, str | None]


async def states(rig: Rig) -> dict[str, State]:
    """``{external id: (state, reason)}`` of every coverage row of the source."""
    return {
        row[0]: (row[1], row[2])
        for row in await rig.rows(
            "SELECT a.external_id, c.state, c.reason FROM coverage_items c "
            "JOIN assets a ON a.id = c.asset_id WHERE c.source_id = %s",
            rig.source_id,
        )
    }


async def state_of(rig: Rig, ext: str) -> State | None:
    return (await states(rig)).get(ext)


async def view(rig: Rig) -> dict[str | None, tuple[int, ...]]:
    """The ``coverage_counts`` view by the collection's external id (None: no collection):
    the six counts in the order of ``SIX``, then the total."""
    rows = await rig.rows(
        "SELECT k.external_id, v.discovered, v.indexed, v.stale, v.denied, v.skipped, v.failed, "
        "v.total FROM coverage_counts v LEFT JOIN collections k ON k.id = v.collection_id "
        "WHERE v.source_id = %s",
        rig.source_id,
    )
    return {row[0]: tuple(int(n) for n in row[1:]) for row in rows}


async def totals(rig: Rig) -> dict[str, int]:
    """The view summed over the source's collections: each state, then ``total``."""
    found = await view(rig)
    summed = [sum(column) for column in zip(*found.values(), strict=True)] if found else [0] * 7
    return dict(zip((*SIX, "total"), summed, strict=True))


async def check(rig: Rig) -> dict[str, int]:
    """The invariants of the coverage inventory; returns the totals.

    Every live asset has exactly one row, no deleted asset or tombstone has one, the six counts
    sum to the total and to the number of live assets, each row copies its asset's collection, and
    a row agrees with the current revision: ``indexed`` needs a fetched one, and a current revision
    that is denied, skipped or failed gives that state (a fetched revision is never downgraded, so
    the other direction does not hold).
    """
    one = await rig.one(
        "SELECT count(*) FROM assets WHERE source_id = %s AND deleted_at IS NULL", rig.source_id
    )
    live = int(one)
    assert (
        await rig.one("SELECT count(*) FROM coverage_items WHERE source_id = %s", rig.source_id)
        == live
    )
    assert (
        await rig.one(
            "SELECT count(*) FROM assets a LEFT JOIN coverage_items c ON c.asset_id = a.id "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL AND c.asset_id IS NULL",
            rig.source_id,
        )
        == 0
    ), "a live asset has no coverage row"
    assert (
        await rig.one(
            "SELECT count(*) FROM coverage_items c JOIN assets a ON a.id = c.asset_id "
            "WHERE a.source_id = %s AND a.deleted_at IS NOT NULL",
            rig.source_id,
        )
        == 0
    ), "a deleted asset or a tombstone has a coverage row"
    assert (
        await rig.one(
            "SELECT count(*) FROM coverage_items c JOIN assets a ON a.id = c.asset_id "
            "WHERE a.source_id = %s AND c.collection_id IS DISTINCT FROM a.collection_id",
            rig.source_id,
        )
        == 0
    ), "a row holds another collection than its asset"
    assert (
        await rig.one(
            "SELECT count(*) FROM coverage_items c JOIN assets a ON a.id = c.asset_id "
            "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
            "WHERE a.source_id = %s AND ((c.state = 'indexed' AND r.crawl_status IS DISTINCT FROM "
            "'fetched') OR (r.crawl_status IN ('denied', 'skipped', 'failed') "
            "AND r.crawl_status <> c.state))",
            rig.source_id,
        )
        == 0
    ), "a row disagrees with the current revision"
    found = await totals(rig)
    assert sum(found[name] for name in SIX) == found["total"] == live
    return found
