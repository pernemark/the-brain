"""Counts for callers (M03-4 criteria 2 and 7; amendment M03-4 prep 5 a to e). Real PostgreSQL,
coverage written by the engine (M02-6) for the corpus of ``corpus.py``; synthetic data only.

``views.visible_counts`` takes which assets count only from evaluator decisions and groups by
``assets.collection_id``. The operator's unfiltered view is read here only to show the difference.
"""

from __future__ import annotations

import pytest

from brain.permissions import views
from brain.permissions.views import VisibleCounts
from tests.permissions.leak.corpus import FRESHNESS, SUBJECTS, Corpus
from tests.permissions.leak.harness import EMPTY_LIST, NEVER, AConn, counted, serialise

pytestmark = pytest.mark.anyio


async def counts_of(conn: AConn, corpus: Corpus, name: str) -> list[VisibleCounts]:
    return await views.visible_counts(
        conn, corpus.subject(name), corpus.scope(name), corpus.source, freshness=FRESHNESS
    )


def by_collection(counts: list[VisibleCounts]) -> dict[object, VisibleCounts]:
    return {c.collection_id: c for c in counts}


async def state(corpus: Corpus, key: str) -> str:
    return str(
        await corpus.rig.one(
            "SELECT state FROM coverage_items WHERE asset_id = %s", corpus.ids[key]
        )
    )


# --- (d) and criterion 7: exact counts per subject and collection --------------------------------


@pytest.mark.parametrize("name", SUBJECTS)
async def test_counts_equal_the_plan_and_the_listing(
    conn: AConn, corpus: Corpus, name: str
) -> None:
    counts = await counts_of(conn, corpus, name)
    assert counts == corpus.expected_counts(name)
    listed = await views.visible_assets(
        conn,
        corpus.subject(name),
        corpus.scope(name),
        corpus.source,
        limit=views.MAX_LIMIT,
        freshness=FRESHNESS,
    )
    assert sum(c.total for c in counts) == len(listed)
    # Sorted by collection id, the group without a collection first.
    keys = [c.collection_id for c in counts]
    assert keys == sorted(keys, key=lambda k: (k is not None, str(k)))


async def test_the_operator_view_counts_more_than_any_caller(conn: AConn, corpus: Corpus) -> None:
    """Not vacuous: the unfiltered view of the same source holds the hidden assets."""
    raw = await corpus.rig.rows(
        "SELECT sum(total) FROM coverage_counts WHERE source_id = %s", corpus.source
    )
    for name in SUBJECTS:
        filtered = sum(c.total for c in await counts_of(conn, corpus, name))
        assert filtered < int(raw[0][0])


async def test_a_collection_with_only_invisible_assets_is_left_out_like_an_empty_one(
    conn: AConn, corpus: Corpus
) -> None:
    c3, c4 = corpus.collections["c3"], corpus.collections["c4"]
    for name in ("alice", "bob"):  # c3 holds only admins items; c4 is empty
        counts = await counts_of(conn, corpus, name)
        assert {c.collection_id for c in counts}.isdisjoint({c3, c4})
        assert all(c.total > 0 for c in counts)
    assert c3 in by_collection(await counts_of(conn, corpus, "indexer"))


async def test_a_source_out_of_scope_counts_like_one_that_never_existed(
    conn: AConn, corpus: Corpus
) -> None:
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    never = await counted(conn, subject, scope, NEVER)
    assert never == EMPTY_LIST
    assert await counted(conn, subject, scope, corpus.other.source_id) == never
    await conn.execute(
        "UPDATE sources SET enabled = false WHERE id = %s", (corpus.other.source_id,)
    )
    wide = corpus.scope("alice", corpus.source, corpus.other.source_id)
    assert await counted(conn, subject, wide, corpus.other.source_id) == never


# --- (a) and (b): `indexed` is not a visibility fact ----------------------------------------------


async def test_a_revoked_indexed_asset_is_not_counted_while_its_row_says_indexed(
    conn: AConn, corpus: Corpus
) -> None:
    assert await state(corpus, "r1") == "indexed"
    c2 = corpus.collections["c2"]
    alice = by_collection(await counts_of(conn, corpus, "alice"))[c2]
    assert (alice.indexed, alice.skipped, alice.total) == (1, 1, 2)  # a4 and s1, not r1
    indexer = by_collection(await counts_of(conn, corpus, "indexer"))[c2]
    assert (indexer.indexed, indexer.total) == (1, 1)  # r1, granted to admins after revocation


async def test_an_indexed_asset_with_error_or_unknown_evidence_is_not_counted(
    conn: AConn, corpus: Corpus
) -> None:
    for key in ("u1", "e1", "p1", "st1"):
        assert await state(corpus, key) == "indexed"
    c1 = corpus.collections["c1"]
    alice = by_collection(await counts_of(conn, corpus, "alice"))[c1]
    # a1 and a3 indexed, f1 failed; u1 (unknown), p1 (error) and st1 (stale) are not counted.
    assert (alice.indexed, alice.failed, alice.total) == (2, 1, 3)
    c2 = corpus.collections["c2"]
    assert by_collection(await counts_of(conn, corpus, "bob"))[c2].total == 1  # a4; e1 not


# --- (c): the group is the asset's collection, never the copy in the state row -------------------


async def test_counts_group_by_the_assets_collection(conn: AConn, corpus: Corpus) -> None:
    c1, c3 = corpus.collections["c1"], corpus.collections["c3"]
    before = await counts_of(conn, corpus, "alice")
    # The engine copies the asset's collection into the row whenever it writes it, and no change
    # moves an asset without a coverage write, so the lagging copy is made by an UPDATE here.
    await conn.execute(
        "UPDATE coverage_items SET collection_id = %s WHERE asset_id = %s",
        (c3, corpus.ids["a1"]),
    )
    after = await counts_of(conn, corpus, "alice")
    assert after == before
    assert c3 not in by_collection(after)
    assert by_collection(after)[c1].total == 3


# --- (e): a visible asset without a state row ----------------------------------------------------


async def test_a_visible_asset_without_a_row_counts_in_total_only(
    conn: AConn, corpus: Corpus
) -> None:
    assert not await corpus.rig.rows(
        "SELECT 1 FROM coverage_items WHERE asset_id = %s", corpus.ids["x1"]
    )
    loose = by_collection(await counts_of(conn, corpus, "alice"))[None]
    assert loose == VisibleCounts(None, 0, 1, 0, 0, 0, 0, 2)  # a6 indexed, x1 in no state


async def test_counts_hold_no_reason(conn: AConn, corpus: Corpus) -> None:
    text = serialise(await counts_of(conn, corpus, "alice"))
    assert "reason" not in text.lower()
    assert "not indexed" not in text
    assert "ConnectorError" not in text


def test_no_query_of_views_selects_a_reason() -> None:
    queries = [v for k, v in vars(views).items() if isinstance(v, str) and "SELECT" in v]
    assert len(queries) >= 4
    for query in queries:
        assert "reason" not in query.lower()
