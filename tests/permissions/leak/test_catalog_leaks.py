"""Catalog queries and cached decisions (M03-4 criteria 1, 3, 6, 7; amendments M01-9 1, M02-10 2,
M02-11 1, M03-4 prep 2, 3 and 6). Real PostgreSQL, the corpus of ``corpus.py``; synthetic only."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from brain.core.principals import Subject, parse_principal
from brain.permissions import evaluator, views
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import VISIBLE, Decision
from brain.permissions.scope_policy import EMPTY_ENTITLEMENT, EffectiveScope, Entitlement, intersect
from brain.permissions.views import VisibleAsset, VisibleCounts
from tests.permissions.leak.corpus import (
    FRESHNESS,
    OTHER_SOURCE_CANARY,
    PLAN,
    STALE_PATH_CANARY,
    SUBJECTS,
    Corpus,
    reason_canary,
)
from tests.permissions.leak.harness import (
    EMPTY_ASSET,
    EMPTY_LIST,
    NEVER,
    AConn,
    CountingConnection,
    assert_no_canary,
    every_surface,
    get,
    listed,
    planned,
    serialise,
)

pytestmark = pytest.mark.anyio


async def assets_of(
    conn: AConn, corpus: Corpus, name: str, limit: int = 1000
) -> list[VisibleAsset]:
    return await views.visible_assets(
        conn,
        corpus.subject(name),
        corpus.scope(name),
        corpus.source,
        limit=limit,
        freshness=FRESHNESS,
    )


# --- criteria 1, 3 and 7: each subject sees exactly what is planned, and no other canary ---------


@pytest.mark.parametrize("name", SUBJECTS)
async def test_each_subject_sees_exactly_the_planned_assets(
    conn: AConn, corpus: Corpus, name: str
) -> None:
    subject, scope = corpus.subject(name), corpus.scope(name)
    shown = await assets_of(conn, corpus, name)
    assert [a.path for a in shown] == corpus.expected_paths(name)
    assert {a.id for a in shown} == {corpus.ids[p.key] for p in corpus.visible(name)}
    for planned_asset in PLAN:
        found = await views.get_asset(
            conn, subject, scope, corpus.ids[planned_asset.key], freshness=FRESHNESS
        )
        if name in planned_asset.seen_by:
            assert found is not None
            assert found.path == planned_asset.path
            assert found in shown
        else:
            assert found is None, planned_asset.key


@pytest.mark.parametrize("name", SUBJECTS)
async def test_no_invisible_canary_in_any_surface(conn: AConn, corpus: Corpus, name: str) -> None:
    outputs = await every_surface(conn, corpus, corpus.subject(name), corpus.scope(name))
    assert_no_canary("\n".join(outputs.values()), corpus.invisible_canaries(name))
    # The canaries of what the subject may see do appear: the assertion is not vacuous.
    for visible in corpus.visible(name):
        assert visible.canary in outputs["list:main"]


# --- amendment M02-10 2: one answer for every invisible case -----------------------------------


async def test_every_invisible_asset_answers_like_an_id_that_never_existed(
    conn: AConn, corpus: Corpus
) -> None:
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    never = await get(conn, subject, scope, NEVER)
    assert never == EMPTY_ASSET
    hidden = [p.key for p in PLAN if "alice" not in p.seen_by]
    assert {"u1", "e1", "p1", "d1", "t1", "z1", "r1", "st1", "x2", "a2", "a5"} <= set(hidden)
    for key in hidden:
        assert await get(conn, subject, scope, corpus.ids[key]) == never, key
    assert corpus.other_asset is not None
    assert await get(conn, subject, scope, corpus.other_asset) == never  # out of scope


async def test_a_source_outside_the_scope_answers_like_one_that_never_existed(
    conn: AConn, corpus: Corpus
) -> None:
    subject = corpus.subject("alice")
    narrow = corpus.scope("alice", corpus.source)
    never = await listed(conn, subject, narrow, NEVER)
    assert never == EMPTY_LIST
    assert await listed(conn, subject, narrow, corpus.other.source_id) == never
    counts = await views.visible_counts(
        conn, subject, narrow, corpus.other.source_id, freshness=FRESHNESS
    )
    assert serialise(counts) == EMPTY_LIST
    # In scope, the other source's public asset is listed: the narrowing is what hid it.
    wide = corpus.scope("alice", corpus.source, corpus.other.source_id)
    assert await listed(conn, subject, wide, corpus.other.source_id) != never


@pytest.mark.parametrize("value", ["not-a-uuid", None, 7])
async def test_an_id_that_is_not_a_uuid_answers_the_same(
    conn: AConn, corpus: Corpus, value: object
) -> None:
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    assert await views.get_asset(conn, subject, scope, value, freshness=FRESHNESS) is None  # type: ignore[arg-type]
    assert str(corpus.ids["a1"]) != value
    found = await views.get_asset(
        conn,
        subject,
        scope,
        str(corpus.ids["a1"]),  # type: ignore[arg-type]
        freshness=FRESHNESS,
    )
    assert found is None
    listed_out = await views.visible_assets(
        conn,
        subject,
        scope,
        str(corpus.source),  # type: ignore[arg-type]
        limit=10,
        freshness=FRESHNESS,
    )
    assert listed_out == []


# --- amendment M01-9 1: tombstones and deleted assets -------------------------------------------


async def test_tombstone_and_deleted_asset_never_surface(conn: AConn, corpus: Corpus) -> None:
    rows = await corpus.rig.rows(
        "SELECT external_id FROM assets WHERE source_id = %s AND deleted_at IS NOT NULL "
        "AND current_evidence_id IS NULL AND current_revision_id IS NULL",
        corpus.source,
    )
    assert [r[0] for r in rows] == [planned("t1").ext]  # the corpus does hold a tombstone
    # d1 was public-to-readers before its deletion, and a stale change was logged on it.
    assert await corpus.rig.one(
        "SELECT count(*) FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.external_id = %s AND c.kind = 'ignored'",
        planned("d1").ext,
    )
    for name in SUBJECTS:
        outputs = await every_surface(conn, corpus, corpus.subject(name), corpus.scope(name))
        text = "\n".join(outputs.values())
        assert_no_canary(text, [planned("t1").canary, planned("d1").canary, STALE_PATH_CANARY])
        assert outputs["get:t1"] == outputs["get:d1"] == outputs["get:never"] == EMPTY_ASSET


async def test_views_own_queries_keep_only_live_assets_of_the_scope(
    conn: AConn, corpus: Corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Standing rule 2, defence in depth: with an evaluator that allowed everything, the queries
    of ``views`` return no deleted asset, no tombstone and nothing of a source out of scope."""

    async def allow(*args: Any, **kwargs: Any) -> Decision:
        return VISIBLE

    async def allow_all(conn: Any, subject: Any, scope: Any, ids: Any, **kwargs: Any) -> set[Any]:
        return set(ids)

    monkeypatch.setattr(evaluator, "decide", allow)
    monkeypatch.setattr(evaluator, "visible", allow_all)
    subject, scope = corpus.subject("bob"), corpus.scope("bob")
    gone = [planned("t1").canary, planned("d1").canary, STALE_PATH_CANARY, OTHER_SOURCE_CANARY]
    outputs = await every_surface(conn, corpus, subject, scope)
    assert_no_canary("\n".join(outputs.values()), gone)
    assert outputs["get:t1"] == outputs["get:d1"] == outputs["get:other"] == EMPTY_ASSET
    assert outputs["list:other"] == outputs["counts:other"] == EMPTY_LIST
    # The stub is in force: bob is now shown assets the evaluator would hide.
    assert planned("a1").canary in outputs["list:main"]
    counts = await views.visible_counts(conn, subject, scope, corpus.source, freshness=FRESHNESS)
    live = sum(1 for p in PLAN if p.live)
    assert sum(c.total for c in counts) == live


# --- amendment M03-4 prep 2: the interface and `limit` ------------------------------------------


def test_the_output_types_hold_exactly_the_agreed_fields() -> None:
    asset_fields = [f.name for f in dataclasses.fields(VisibleAsset)]
    assert asset_fields == [
        "id",
        "source_id",
        "collection_id",
        "path",
        "title",
        "canonical_url",
        "current_revision_id",
    ]
    counts_fields = [f.name for f in dataclasses.fields(VisibleCounts)]
    assert counts_fields == [
        "collection_id",
        "discovered",
        "indexed",
        "stale",
        "denied",
        "skipped",
        "failed",
        "total",
    ]
    assert VisibleAsset.__dataclass_params__.frozen  # type: ignore[attr-defined]
    assert VisibleCounts.__dataclass_params__.frozen  # type: ignore[attr-defined]


@pytest.mark.parametrize("limit", [0, -1, 1001, 10**9, True, 1.0, "5", None])
async def test_limit_outside_1_to_1000_is_refused(
    conn: AConn, corpus: Corpus, limit: object
) -> None:
    with pytest.raises(ValueError, match=r"^limit must be a whole number from 1 to 1000$"):
        await views.visible_assets(
            conn,
            corpus.subject("alice"),
            corpus.scope("alice"),
            corpus.source,
            limit=limit,  # type: ignore[arg-type]
            freshness=FRESHNESS,
        )


@pytest.mark.parametrize("name", SUBJECTS)
async def test_limit_counts_visible_assets_only(conn: AConn, corpus: Corpus, name: str) -> None:
    full = await assets_of(conn, corpus, name)
    # The first live path is alice's only: for bob and the indexer invisible assets sort first.
    first = min((p for p in PLAN if p.live), key=lambda p: p.path)
    assert first.seen_by == {"alice"}
    for limit in range(1, len(full) + 3):
        assert await assets_of(conn, corpus, name, limit) == full[:limit]


@pytest.mark.parametrize("page", [1, 2, 3])
async def test_paging_never_shortens_a_result(
    conn: AConn, corpus: Corpus, page: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pages smaller than the hidden runs between visible assets: every page is filtered and the
    next one read until ``limit`` visible assets are found or the source ends."""
    expected = {name: await assets_of(conn, corpus, name) for name in SUBJECTS}
    monkeypatch.setattr(views, "_MIN_PAGE", page)
    for name in SUBJECTS:
        for limit in range(1, len(expected[name]) + 2):
            assert await assets_of(conn, corpus, name, limit) == expected[name][:limit]


# --- amendment M02-11 1 and M03-4 prep 3: principals of the scope, never of the subject --------


async def test_a_subject_wider_than_its_scope_gets_the_empty_answer(
    conn: AConn, corpus: Corpus
) -> None:
    readers = parse_principal(corpus.rig.principal("readers"))
    editors = parse_principal(corpus.rig.principal("editors"))
    wide = Subject("user", "alice", [readers, editors])
    # A narrower entitlement: the subject's own principal and readers, not editors.
    entitlement = Entitlement(frozenset({corpus.source}), frozenset({readers, wide.own_principal}))
    narrow = intersect(None, entitlement)
    assert editors in wide.principals
    assert editors not in narrow.principals
    a2 = corpus.ids["a2"]  # granted to editors only
    outputs = {
        "get": await get(conn, wide, narrow, a2),
        "list": await listed(conn, wide, narrow, corpus.source),
        "counts": serialise(
            await views.visible_counts(conn, wide, narrow, corpus.source, freshness=FRESHNESS)
        ),
    }
    never = {
        "get": await get(conn, wide, narrow, NEVER),
        "list": await listed(conn, wide, narrow, NEVER),
        "counts": serialise(
            await views.visible_counts(conn, wide, narrow, NEVER, freshness=FRESHNESS)
        ),
    }
    assert outputs == never == {"get": EMPTY_ASSET, "list": EMPTY_LIST, "counts": EMPTY_LIST}
    assert_no_canary("".join(outputs.values()), [planned("a2").canary])
    # Control: the same subject with a scope of its own principals sees a2.
    equal = EffectiveScope(frozenset({corpus.source}), wide.principals, narrowed=False)
    found = await views.get_asset(conn, wide, equal, a2, freshness=FRESHNESS)
    assert found is not None
    assert found.id == a2
    assert planned("a2").canary in await listed(conn, wide, equal, corpus.source)


async def test_an_empty_scope_from_an_empty_mapping_gets_the_empty_answer(
    conn: AConn, corpus: Corpus
) -> None:
    nobody = Subject("user", "alice", [])
    empty = intersect(None, EMPTY_ENTITLEMENT)
    for key in ("a3", "a1"):  # a3 is public
        assert await get(conn, nobody, empty, corpus.ids[key]) == EMPTY_ASSET
    assert await listed(conn, nobody, empty, corpus.source) == EMPTY_LIST
    counts = await views.visible_counts(conn, nobody, empty, corpus.source, freshness=FRESHNESS)
    assert counts == []


async def test_a_lookalike_scope_or_subject_type_gets_the_empty_answer(
    conn: AConn, corpus: Corpus
) -> None:
    class LooseScope(EffectiveScope):
        pass

    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    loose = LooseScope(scope.sources, scope.principals, narrowed=False)
    assert await get(conn, subject, loose, corpus.ids["a1"]) == EMPTY_ASSET
    assert await listed(conn, subject, loose, corpus.source) == EMPTY_LIST
    assert await get(conn, subject, scope, corpus.ids["a1"]) != EMPTY_ASSET


class LooseScope(EffectiveScope):
    pass


class LooseSubject(Subject):
    pass


def unanswered_pairs(corpus: Corpus) -> dict[str, tuple[Subject, EffectiveScope]]:
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    readers = parse_principal(corpus.rig.principal("readers"))
    editors = parse_principal(corpus.rig.principal("editors"))
    wide = Subject("user", "alice", [readers, editors])
    return {
        "lookalike scope": (subject, LooseScope(scope.sources, scope.principals, narrowed=False)),
        "lookalike subject": (LooseSubject("user", "alice", [readers]), scope),
        "subject wider than scope": (wide, scope),
        "scope wider than subject": (Subject("user", "alice", []), scope),
        "empty mapping": (Subject("user", "alice", []), intersect(None, EMPTY_ENTITLEMENT)),
    }


@pytest.mark.parametrize(
    "case",
    [
        "lookalike scope",
        "lookalike subject",
        "subject wider than scope",
        "scope wider than subject",
        "empty mapping",
    ],
)
async def test_a_pair_views_does_not_answer_for_reads_nothing(
    conn: AConn, corpus: Corpus, case: str
) -> None:
    """Amendment M03-4 prep 3: the uniform empty answer, before any query."""
    subject, scope = unanswered_pairs(corpus)[case]
    counting: Any = CountingConnection(conn)
    a3 = corpus.ids["a3"]  # public
    assert await views.get_asset(counting, subject, scope, a3, freshness=FRESHNESS) is None
    listed_out = await views.visible_assets(
        counting, subject, scope, corpus.source, limit=10, freshness=FRESHNESS
    )
    counts = await views.visible_counts(
        counting, subject, scope, corpus.source, freshness=FRESHNESS
    )
    assert listed_out == []
    assert counts == []
    assert counting.statements == 0
    # Control: the pair resolve builds does read.
    own: Any = CountingConnection(conn)
    alice = corpus.subject("alice")
    assert await views.get_asset(own, alice, corpus.scope("alice"), a3, freshness=FRESHNESS)
    assert own.statements > 0


# --- amendment M03-4 prep 6: no reason in any output ---------------------------------------------


@pytest.mark.parametrize("name", SUBJECTS)
async def test_no_reason_reaches_any_output(conn: AConn, corpus: Corpus, name: str) -> None:
    outputs = await every_surface(conn, corpus, corpus.subject(name), corpus.scope(name))
    text = "\n".join(outputs.values())
    reasons = [reason_canary(p.n) for p in PLAN if p.state == "skipped"]
    assert_no_canary(text, [*reasons, "not indexed", "ConnectorError"])
    stored = await corpus.rig.rows(
        "SELECT reason FROM coverage_items WHERE source_id = %s AND reason IS NOT NULL",
        corpus.source,
    )
    assert {r[0] for r in stored} >= {f"not indexed {m}" for m in reasons} | {"ConnectorError"}


# --- criterion 6: cached decisions ---------------------------------------------------------------


async def test_a_cached_visible_decision_ends_at_revocation(conn: AConn, corpus: Corpus) -> None:
    cache = DecisionCache(3600)
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    a1 = corpus.ids["a1"]
    assert planned("a1").canary in await get(conn, subject, scope, a1, cache)
    assert len(cache) > 0
    corpus.rig.backend.set_permissions(planned("a1").ext, [corpus.rig.principal("admins")])
    await corpus.rig.reconcile()
    assert await get(conn, subject, scope, a1, cache) == EMPTY_ASSET
    text = await listed(conn, subject, scope, corpus.source, cache=cache)
    assert_no_canary(text, [planned("a1").canary])


async def test_a_cached_visible_decision_ends_at_deletion(conn: AConn, corpus: Corpus) -> None:
    cache = DecisionCache(3600)
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    a6 = corpus.ids["a6"]
    assert planned("a6").canary in await listed(conn, subject, scope, corpus.source, cache=cache)
    corpus.rig.backend.delete(planned("a6").ext)
    await corpus.rig.sync()
    assert await get(conn, subject, scope, a6, cache) == EMPTY_ASSET
    text = await listed(conn, subject, scope, corpus.source, cache=cache)
    assert_no_canary(text, [planned("a6").canary])
    counts = await views.visible_counts(
        conn, subject, scope, corpus.source, freshness=FRESHNESS, cache=cache
    )
    loose = [c for c in counts if c.collection_id is None]
    assert [c.total for c in loose] == [1]  # x1 is left; a6 is no longer counted


async def test_two_subjects_never_share_a_cached_decision(conn: AConn, corpus: Corpus) -> None:
    cache = DecisionCache(3600)
    alice, bob = corpus.subject("alice"), corpus.subject("bob")
    for _ in range(2):  # the second round is served from the cache where it can be
        alice_out = await every_surface(conn, corpus, alice, corpus.scope("alice"), cache)
        bob_out = await every_surface(conn, corpus, bob, corpus.scope("bob"), cache)
        assert_no_canary("\n".join(alice_out.values()), corpus.invisible_canaries("alice"))
        assert_no_canary("\n".join(bob_out.values()), corpus.invisible_canaries("bob"))
        assert planned("a1").canary in alice_out["get:a1"]
        assert bob_out["get:a1"] == EMPTY_ASSET
        assert planned("a2").canary in bob_out["get:a2"]
        assert alice_out["get:a2"] == EMPTY_ASSET
