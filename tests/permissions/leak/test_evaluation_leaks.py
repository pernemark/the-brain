"""Effective-permission evaluation through every surface (M03-4 criterion 4; amendments M02-10 1,
3 and 4, M03-4 prep 2). Real PostgreSQL, the corpus of ``corpus.py``; synthetic data only.

The reason codes are read here from ``evaluator.decide`` to show which case each asset is; no
surface of ``views`` returns them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from brain.permissions import evaluator, views
from brain.permissions.evaluator import FACTS_FROM
from tests.permissions.leak.corpus import FRESHNESS, SUBJECTS, Corpus
from tests.permissions.leak.harness import (
    EMPTY_ASSET,
    EMPTY_LIST,
    NEVER,
    AConn,
    assert_no_canary,
    every_surface,
    get,
    listed,
    planned,
    serialise,
)

pytestmark = pytest.mark.anyio

# Asset key, the subject that would see it but for the case, the internal reason.
CASES = [
    ("u1", "alice", "evidence_unknown"),  # status unknown
    ("e1", "alice", "evidence_unknown"),  # status error (the read failed)
    ("x2", "alice", "no_evidence"),  # no evidence row at all
    ("st1", "alice", "evidence_stale"),  # read one window and one second before the build
    ("r1", "alice", "no_grant"),  # readers until a later read revoked it
    ("d1", "alice", "deleted"),  # deleted at the source (D13)
    ("t1", "alice", "deleted"),  # a tombstone
]


@pytest.mark.parametrize(("key", "name", "reason"), CASES, ids=[c[0] for c in CASES])
async def test_each_evaluation_case_is_invisible_everywhere(
    conn: AConn, corpus: Corpus, key: str, name: str, reason: str
) -> None:
    subject, scope = corpus.subject(name), corpus.scope(name)
    asset_id = corpus.ids[key]
    decided = await evaluator.decide(conn, subject, scope, asset_id, freshness=FRESHNESS)
    assert decided.reason == reason
    outputs = await every_surface(conn, corpus, subject, scope)
    assert outputs[f"get:{key}"] == outputs["get:never"] == EMPTY_ASSET
    assert_no_canary("\n".join(outputs.values()), [planned(key).canary])
    for text in outputs.values():
        assert reason not in text


async def test_public_evidence_on_an_out_of_scope_source_is_invisible(
    conn: AConn, corpus: Corpus
) -> None:
    other = corpus.other_asset
    assert other is not None
    for name in SUBJECTS:
        subject, scope = corpus.subject(name), corpus.scope(name)
        decided = await evaluator.decide(conn, subject, scope, other, freshness=FRESHNESS)
        assert decided.reason == "out_of_scope"
        outputs = await every_surface(conn, corpus, subject, scope)
        assert outputs["get:other"] == EMPTY_ASSET
        assert outputs["list:other"] == outputs["list:never"] == EMPTY_LIST
        assert outputs["counts:other"] == outputs["counts:never"] == EMPTY_LIST
        assert_no_canary("\n".join(outputs.values()), corpus.invisible_canaries(name))


async def test_the_stale_case_is_one_second_past_the_window(conn: AConn, corpus: Corpus) -> None:
    """st1's evidence was read one window and one second before the corpus was built (the exact
    boundary is tested on the pure rule, ``tests/permissions/test_permission_policy.py``)."""
    read_at = await corpus.rig.one(
        "SELECT e.read_at FROM assets a JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.id = %s",
        corpus.ids["st1"],
    )
    age = datetime.now(UTC) - read_at
    window = timedelta(seconds=FRESHNESS.default_seconds)
    assert window + timedelta(seconds=1) <= age < window + timedelta(minutes=5)


# --- amendment M02-10 1: platform principals in evidence -----------------------------------------


async def test_platform_principals_reported_by_a_connector_grant_nothing(
    conn: AConn, corpus: Corpus
) -> None:
    p1 = corpus.ids["p1"]
    stored = await corpus.rig.rows(
        "SELECT status, principals FROM permission_evidence WHERE asset_id = %s", p1
    )
    assert stored
    assert {row[0] for row in stored} == {"error"}
    held = await corpus.rig.rows(
        "SELECT count(*) FROM permission_evidence WHERE principals && %s::text[]",
        ["user:id/alice", "service:name/indexer"],
    )
    assert held[0][0] == 0
    for name in ("alice", "indexer"):  # the user and the service the connector named, in scope
        subject, scope = corpus.subject(name), corpus.scope(name)
        assert corpus.source in scope.sources
        outputs = await every_surface(conn, corpus, subject, scope)
        assert outputs["get:p1"] == EMPTY_ASSET
        assert_no_canary("\n".join(outputs.values()), [planned("p1").canary])


# --- amendment M02-10 3 and M03-4 prep 2: errors ------------------------------------------------


class FailingFacts:
    """The given connection, except that the evaluator's reads of the facts fail."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner
        self.failed = 0

    async def execute(self, query: Any, params: Any = None) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        if FACTS_FROM in text:
            self.failed += 1
            raise psycopg.OperationalError("facts unavailable")
        return await self.inner.execute(query, params)


class FailingViews:
    """The given connection, except that the queries ``views`` runs itself fail."""

    def __init__(self, inner: AConn) -> None:
        self.inner = inner

    async def execute(self, query: Any, params: Any = None) -> Any:
        text = query.decode() if isinstance(query, bytes) else str(query)
        if FACTS_FROM not in text:
            raise psycopg.OperationalError("views query failed")
        return await self.inner.execute(query, params)


async def test_a_failing_evaluator_read_answers_like_invisible(conn: AConn, corpus: Corpus) -> None:
    failing: Any = FailingFacts(conn)
    for name in SUBJECTS:
        subject, scope = corpus.subject(name), corpus.scope(name)
        for planned_asset in corpus.visible(name):
            found = await views.get_asset(
                failing, subject, scope, corpus.ids[planned_asset.key], freshness=FRESHNESS
            )
            assert serialise(found) == EMPTY_ASSET
        listed_out = await views.visible_assets(
            failing, subject, scope, corpus.source, limit=1000, freshness=FRESHNESS
        )
        assert serialise(listed_out) == EMPTY_LIST
        counts = await views.visible_counts(
            failing, subject, scope, corpus.source, freshness=FRESHNESS
        )
        # The output of a source with no visible asset, never a list of zeros.
        assert serialise(counts) == EMPTY_LIST == await listed(conn, subject, scope, NEVER)
    assert failing.failed > 0


async def test_a_failing_views_query_raises_and_returns_nothing(
    conn: AConn, corpus: Corpus
) -> None:
    failing: Any = FailingViews(conn)
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    with pytest.raises(psycopg.OperationalError):
        await views.get_asset(failing, subject, scope, corpus.ids["a1"], freshness=FRESHNESS)
    with pytest.raises(psycopg.OperationalError):
        await views.visible_assets(
            failing, subject, scope, corpus.source, limit=10, freshness=FRESHNESS
        )
    with pytest.raises(psycopg.OperationalError):
        await views.visible_counts(failing, subject, scope, corpus.source, freshness=FRESHNESS)


# --- amendment M02-10 4: a read_at at the end of the datetime range ------------------------------


async def test_a_read_at_at_the_end_of_the_range_hides_only_its_asset(
    conn: AConn, corpus: Corpus
) -> None:
    await conn.execute("SET TIME ZONE 'UTC'")  # the stored instant converts back without overflow
    a1 = corpus.ids["a1"]
    last = datetime.max.replace(tzinfo=UTC) - timedelta(microseconds=1)
    # Stored around the write path, which refuses a read_at in the future (the case under test).
    cursor = await conn.execute(
        "INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
        "VALUES (%s, 'known', %s, %s) RETURNING id",
        (a1, [corpus.rig.principal("readers")], last),
    )
    row = await cursor.fetchone()
    assert row is not None
    await conn.execute("UPDATE assets SET current_evidence_id = %s WHERE id = %s", (row[0], a1))
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    others = [corpus.ids[p.key] for p in corpus.visible("alice") if p.key != "a1"]
    shown = await evaluator.visible(conn, subject, scope, [a1, *others], freshness=FRESHNESS)
    assert shown == set(others)
    decided = await evaluator.decide(conn, subject, scope, a1, freshness=FRESHNESS)
    assert decided.reason == "evidence_unknown"
    listed_ids = [
        a.id
        for a in await views.visible_assets(
            conn, subject, scope, corpus.source, limit=1000, freshness=FRESHNESS
        )
    ]
    assert a1 not in listed_ids
    assert set(listed_ids) == set(others)
    assert await get(conn, subject, scope, a1) == EMPTY_ASSET
