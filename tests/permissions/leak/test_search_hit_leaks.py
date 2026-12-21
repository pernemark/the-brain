"""Per-hit verification of search hits (M08-2 criteria 5 to 9). Real PostgreSQL, the corpus of
``corpus.py``; synthetic data only.

Each hit's payload carries ``SNIPPET-CANARY-<n>`` for its asset; titles and paths carry
``LEAK-CANARY-<n>``. A dropped hit must leave nothing in the serialised output: every dropped case
gives exactly the output of ``verify_hits`` on an empty list."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from brain.core.catalog import evidence
from brain.core.principals import Subject
from brain.permissions import evaluator, index_terms
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.hit_verification import MAX_HITS, Hit, Verified, verify_hits
from brain.permissions.index_terms_policy import matches, query_filter
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from tests.permissions.leak.corpus import (
    FRESHNESS,
    OLDREV_CANARY,
    PLAN,
    SUBJECTS,
    WINDOW,
    Corpus,
    snippet_canary,
)
from tests.permissions.leak.harness import (
    EMPTY_VERIFIED,
    NEVER,
    AConn,
    CountingConnection,
    assert_no_canary,
    connect,
    corpus_hits,
    planned,
    serialise,
    snippet,
)
from tests.permissions.leak.test_catalog_leaks import unanswered_pairs
from tests.permissions.leak.test_evaluation_leaks import FailingFacts, FailingViews
from tests.permissions.support import set_enabled

pytestmark = pytest.mark.anyio
HITS_TEXT = "^hits must be a list or tuple of at most 1000 hits$"


def hit(corpus: Corpus, key: str, payload: str | None = None) -> Hit[str]:
    """A hit on ``key`` at its current revision as built (a random id where there is none)."""
    revision = corpus.revisions.get(key) or uuid.uuid4()
    return Hit(corpus.ids[key], revision, payload or snippet(planned(key).n))


async def verify(
    conn: Any,
    subject: Subject,
    scope: EffectiveScope,
    hits: Sequence[Hit[Any]],
    *,
    freshness: Freshness = FRESHNESS,
    cache: DecisionCache | None = None,
) -> Verified[Any]:
    return await verify_hits(conn, subject, scope, hits, freshness=freshness, cache=cache)


async def for_name(
    conn: Any, corpus: Corpus, name: str, hits: Sequence[Hit[Any]], **kwargs: Any
) -> Verified[Any]:
    return await verify(conn, corpus.subject(name), corpus.scope(name), hits, **kwargs)


def kept(found: Verified[Any]) -> list[UUID]:
    return [h.asset.id for h in found.hits]


async def revision_status(corpus: Corpus, revision_id: UUID | None) -> str | None:
    if revision_id is None:
        return None
    return str(
        await corpus.rig.one("SELECT crawl_status FROM asset_revisions WHERE id = %s", revision_id)
    )


async def revoke(conn: AConn, corpus: Corpus, key: str) -> None:
    """A revocation recorded in the catalog: new current evidence granting admins only."""
    admins = [corpus.rig.principal("admins")]
    when = datetime.now(UTC) - timedelta(milliseconds=1)
    await evidence.record(conn, corpus.ids[key], "known", admins, when)


async def set_read_at(conn: AConn, corpus: Corpus, key: str, read_at: datetime) -> None:
    """Current ``known`` evidence for readers read at ``read_at``, written around the write path
    (which keeps a newer read current)."""
    cursor = await conn.execute(
        "INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
        "VALUES (%s, 'known', %s, %s) RETURNING id",
        (corpus.ids[key], [corpus.rig.principal("readers")], read_at),
    )
    row = await cursor.fetchone()
    assert row is not None
    await conn.execute(
        "UPDATE assets SET current_evidence_id = %s WHERE id = %s", (row[0], corpus.ids[key])
    )


async def new_revision(corpus: Corpus, key: str) -> UUID:
    """A new fetched revision of ``key`` through the fake connector; its id."""
    ext = planned(key).ext
    corpus.rig.backend.change(ext, f"new content of {key}".encode())
    await corpus.rig.sync()
    current = (await corpus.rig.asset(ext))[3]
    assert current != corpus.revisions[key]
    assert await revision_status(corpus, current) == "fetched"
    return UUID(str(current))


# --- criterion 5: each subject, one hit per corpus asset -----------------------------------------


@pytest.mark.parametrize("name", SUBJECTS)
async def test_each_subject_keeps_exactly_its_visible_fetched_hits(
    conn: AConn, corpus: Corpus, name: str
) -> None:
    hits = corpus_hits(corpus)
    found = await for_name(conn, corpus, name, hits)
    expected = {corpus.ids[p.key] for p in corpus.verified(name)}
    assert expected
    assert kept(found) == [h.asset_id for h in hits if h.asset_id in expected]  # input order
    for verified_hit in found.hits:
        assert await revision_status(corpus, verified_hit.asset.current_revision_id) == "fetched"
    text = serialise(found)
    assert_no_canary(text, corpus.invisible_canaries(name))
    for p in corpus.verified(name):
        assert snippet_canary(p.n) in text
        assert p.canary in text


def dropped_cases() -> list[tuple[str, str]]:
    return [
        ("u1", "alice"),  # unknown evidence
        ("e1", "alice"),  # error evidence
        ("st1", "alice"),  # stale by one second
        ("p1", "alice"),  # platform principals
        ("p1", "indexer"),
        ("x2", "alice"),  # no evidence
        ("r1", "alice"),  # revoked for its former reader
        ("d1", "alice"),  # deleted
        ("t1", "alice"),  # tombstone
        ("f1", "alice"),  # current revision failed
        ("s1", "alice"),  # current revision skipped
        ("x1", "alice"),  # visible, but no revision at all
    ]


@pytest.mark.parametrize(
    ("key", "name"), dropped_cases(), ids=[f"{k}-{n}" for k, n in dropped_cases()]
)
async def test_each_corpus_case_is_dropped_like_an_empty_list(
    conn: AConn, corpus: Corpus, key: str, name: str
) -> None:
    found = await for_name(conn, corpus, name, [hit(corpus, key)])
    assert serialise(found) == serialise(await for_name(conn, corpus, name, [])) == EMPTY_VERIFIED


async def test_failed_and_skipped_current_revisions_are_the_cases_they_claim(
    corpus: Corpus,
) -> None:
    assert await revision_status(corpus, corpus.revisions["f1"]) == "failed"
    assert await revision_status(corpus, corpus.revisions["s1"]) == "skipped"
    assert corpus.revisions["x1"] is None


async def test_a_revoked_hit_is_dropped_though_its_old_terms_still_match(
    conn: AConn, corpus: Corpus
) -> None:
    a1 = corpus.ids["a1"]
    terms = await index_terms.terms_for_assets(conn, [a1], freshness=FRESHNESS)
    alice, scope = corpus.subject("alice"), corpus.scope("alice")
    assert kept(await verify(conn, alice, scope, [hit(corpus, "a1")])) == [a1]
    await revoke(conn, corpus, "a1")
    query = query_filter(alice, scope, datetime.now(UTC))
    assert query is not None
    assert matches(terms[a1].fields(), query)  # the stale index still offers it
    found = await verify(conn, alice, scope, [hit(corpus, "a1")])
    assert serialise(found) == EMPTY_VERIFIED
    # The fresh terms no longer match.
    fresh = await index_terms.terms_for_assets(conn, [a1], freshness=FRESHNESS)
    assert not matches(fresh[a1].fields(), query)


async def test_a_hit_deleted_after_indexing_is_dropped(conn: AConn, corpus: Corpus) -> None:
    a1 = corpus.ids["a1"]
    terms = await index_terms.terms_for_assets(conn, [a1], freshness=FRESHNESS)
    assert a1 in terms
    corpus.rig.backend.delete(planned("a1").ext)
    await corpus.rig.sync()
    found = await for_name(conn, corpus, "alice", [hit(corpus, "a1")])
    assert serialise(found) == EMPTY_VERIFIED
    assert await index_terms.terms_for_assets(conn, [a1], freshness=FRESHNESS) == {}


async def test_a_hit_of_a_source_disabled_after_indexing_is_dropped(
    conn: AConn, corpus: Corpus
) -> None:
    hits = [hit(corpus, "a1"), hit(corpus, "a3")]
    assert len((await for_name(conn, corpus, "alice", hits)).hits) == 2
    await set_enabled(conn, corpus.source, False)
    stale_scope = corpus.scope("alice")  # still names the disabled source
    assert corpus.source in stale_scope.sources
    found = await verify(conn, corpus.subject("alice"), stale_scope, hits)
    assert serialise(found) == EMPTY_VERIFIED


async def test_a_public_hit_of_a_source_outside_the_scope_is_dropped(
    conn: AConn, corpus: Corpus
) -> None:
    assert corpus.other_asset is not None
    other = Hit(corpus.other_asset, corpus.revisions["other"] or NEVER, snippet(21))
    for name in SUBJECTS:
        found = await for_name(conn, corpus, name, [other])
        assert serialise(found) == EMPTY_VERIFIED
        both = corpus.scope(name, corpus.source, corpus.other.source_id)
        shown = await verify(conn, corpus.subject(name), both, [other])
        assert kept(shown) == [corpus.other_asset]  # control: in scope, it is kept


async def test_a_hit_on_an_older_fetched_revision_is_dropped(conn: AConn, corpus: Corpus) -> None:
    old = corpus.revisions["a1"]
    assert old is not None
    current = await new_revision(corpus, "a1")
    assert await revision_status(corpus, old) == "fetched"
    stale = Hit(corpus.ids["a1"], old, f"text {OLDREV_CANARY}")
    found = await for_name(conn, corpus, "alice", [stale])
    assert serialise(found) == EMPTY_VERIFIED
    fresh = await for_name(conn, corpus, "alice", [stale, Hit(corpus.ids["a1"], current, "now")])
    assert [h.payload for h in fresh.hits] == ["now"]
    assert OLDREV_CANARY not in serialise(fresh)


async def test_a_revision_of_another_asset_is_dropped(conn: AConn, corpus: Corpus) -> None:
    a4_revision = corpus.revisions["a4"]
    assert a4_revision is not None
    crossed = Hit(corpus.ids["a1"], a4_revision, snippet(4))
    found = await for_name(conn, corpus, "alice", [crossed])
    assert serialise(found) == EMPTY_VERIFIED


class OddUUID(UUID):
    pass


def malformed(corpus: Corpus) -> list[Any]:
    a1, revision = corpus.ids["a1"], corpus.revisions["a1"]
    assert revision is not None
    return [
        Hit(NEVER, revision, snippet(1)),  # an asset that never existed
        Hit(a1, uuid.uuid4(), snippet(1)),  # a revision that never existed
        Hit(str(a1), revision, snippet(1)),  # type: ignore[arg-type]
        Hit(a1, str(revision), snippet(1)),  # type: ignore[arg-type]
        Hit(OddUUID(str(a1)), revision, snippet(1)),
        Hit(a1, OddUUID(str(revision)), snippet(1)),
        (a1, revision, snippet(1)),
        {"asset_id": a1, "revision_id": revision, "payload": snippet(1)},
        None,
    ]


async def test_nonexistent_ids_and_values_that_are_not_uuids_are_dropped(
    conn: AConn, corpus: Corpus
) -> None:
    for value in malformed(corpus):
        found = await for_name(conn, corpus, "alice", [value])
        assert serialise(found) == EMPTY_VERIFIED, value
    found = await for_name(conn, corpus, "alice", malformed(corpus))
    assert serialise(found) == EMPTY_VERIFIED
    assert kept(await for_name(conn, corpus, "alice", [hit(corpus, "a1")])) == [corpus.ids["a1"]]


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
async def test_a_refused_pair_reads_nothing(conn: AConn, corpus: Corpus, case: str) -> None:
    subject, scope = unanswered_pairs(corpus)[case]
    counting: Any = CountingConnection(conn)
    found = await verify(counting, subject, scope, corpus_hits(corpus))
    assert serialise(found) == EMPTY_VERIFIED
    assert counting.statements == 0
    own: Any = CountingConnection(conn)
    shown = await for_name(own, corpus, "alice", corpus_hits(corpus))
    assert shown.hits
    assert own.statements > 0


# --- criterion 6: titles come from the catalog ---------------------------------------------------


async def test_a_kept_hit_carries_the_catalogs_row_not_the_payloads_claims(
    conn: AConn, corpus: Corpus
) -> None:
    claims = {"title": "a title the index claims", "path": "elsewhere.txt"}
    found = await for_name(conn, corpus, "alice", [hit(corpus, "a1", payload=None)])
    claimed = await for_name(
        conn, corpus, "alice", [Hit(corpus.ids["a1"], corpus.revisions["a1"] or NEVER, claims)]
    )
    row = found.hits[0].asset
    assert claimed.hits[0].asset == row
    assert row.title == f"title {planned('a1').canary}"
    assert row.path == planned("a1").path
    assert claimed.hits[0].payload == claims


async def test_after_a_rename_the_old_revisions_hit_is_dropped(conn: AConn, corpus: Corpus) -> None:
    connector: Any = corpus.rig.connector
    connector.marks[planned("a1").ext] = "RENAMED-MARK"
    old = hit(corpus, "a1")
    current = await new_revision(corpus, "a1")
    assert serialise(await for_name(conn, corpus, "alice", [old])) == EMPTY_VERIFIED
    found = await for_name(conn, corpus, "alice", [Hit(corpus.ids["a1"], current, "x")])
    assert found.hits[0].asset.title == "title RENAMED-MARK"
    assert found.hits[0].asset.current_revision_id == current


# --- criterion 7: counts and existence -----------------------------------------------------------


async def test_the_number_kept_is_the_planned_number(conn: AConn, corpus: Corpus) -> None:
    for name in SUBJECTS:
        found = await for_name(conn, corpus, name, corpus_hits(corpus))
        assert len(found.hits) == len(corpus.verified(name))


async def test_invisible_nonexistent_malformed_and_empty_answer_byte_identically(
    conn: AConn, corpus: Corpus
) -> None:
    invisible = [hit(corpus, p.key) for p in PLAN if "alice" not in p.seen_by]
    nonexistent = [Hit(uuid.uuid4(), uuid.uuid4(), snippet(99)) for _ in range(5)]
    outputs = {
        "invisible": await for_name(conn, corpus, "alice", invisible),
        "with nonexistent": await for_name(conn, corpus, "alice", invisible + nonexistent),
        "malformed": await for_name(conn, corpus, "alice", malformed(corpus)),
        "empty": await for_name(conn, corpus, "alice", []),
        "empty tuple": await for_name(conn, corpus, "alice", ()),
    }
    assert len({serialise(found) for found in outputs.values()}) == 1
    assert serialise(outputs["empty"]) == EMPTY_VERIFIED


async def test_duplicates_are_each_verified_and_kept(conn: AConn, corpus: Corpus) -> None:
    passages = [hit(corpus, "a1", "first passage"), hit(corpus, "a2"), hit(corpus, "a1", "second")]
    found = await for_name(conn, corpus, "alice", passages)
    assert [h.payload for h in found.hits] == ["first passage", "second"]
    assert kept(found) == [corpus.ids["a1"]] * 2


@pytest.mark.parametrize(
    "shape",
    ["too many", "a generator", "a set", "a dict", "a single hit", "none"],
)
async def test_bad_hit_lists_are_refused_before_any_read(
    conn: AConn, corpus: Corpus, shape: str
) -> None:
    one = hit(corpus, "a1")
    values: dict[str, Any] = {
        "too many": [one] * (MAX_HITS + 1),
        "a generator": (h for h in [one]),
        "a set": {one},
        "a dict": {one: 1},
        "a single hit": one,
        "none": None,
    }
    counting: Any = CountingConnection(conn)
    with pytest.raises(ValueError, match=HITS_TEXT):
        await for_name(counting, corpus, "alice", values[shape])
    assert counting.statements == 0


async def test_the_maximum_number_of_hits_is_accepted(conn: AConn, corpus: Corpus) -> None:
    found = await for_name(conn, corpus, "alice", (hit(corpus, "a1"),) * MAX_HITS)
    assert len(found.hits) == MAX_HITS


# --- criterion 8: cached decisions and the freshness bound ---------------------------------------


async def test_a_cached_kept_hit_is_dropped_right_after_a_revocation_or_deletion(
    conn: AConn, corpus: Corpus
) -> None:
    cache = DecisionCache(3600)
    hits = [hit(corpus, "a1"), hit(corpus, "a4")]
    first = await for_name(conn, corpus, "alice", hits, cache=cache)
    assert kept(first) == [corpus.ids["a1"], corpus.ids["a4"]]
    assert len(cache) >= 2
    await revoke(conn, corpus, "a1")
    assert kept(await for_name(conn, corpus, "alice", hits, cache=cache)) == [corpus.ids["a4"]]
    corpus.rig.backend.delete(planned("a4").ext)
    await corpus.rig.sync()
    after = await for_name(conn, corpus, "alice", hits, cache=cache)
    assert serialise(after) == EMPTY_VERIFIED


async def test_two_subjects_never_share_a_cached_decision(conn: AConn, corpus: Corpus) -> None:
    cache = DecisionCache(3600)
    for order in (SUBJECTS, tuple(reversed(SUBJECTS))):
        for name in order:
            found = await for_name(conn, corpus, name, corpus_hits(corpus), cache=cache)
            assert {*kept(found)} == {corpus.ids[p.key] for p in corpus.verified(name)}
            assert_no_canary(serialise(found), corpus.invisible_canaries(name))


async def test_a_shorter_window_never_reuses_a_longer_windows_decision(
    conn: AConn, corpus: Corpus
) -> None:
    two_hours_ago = datetime.now(UTC) - timedelta(hours=2)
    await set_read_at(conn, corpus, "a1", two_hours_ago)
    assert await evidence_end(corpus, "a1") == two_hours_ago + timedelta(seconds=WINDOW)
    cache = DecisionCache(3600)
    day = await for_name(conn, corpus, "alice", [hit(corpus, "a1")], cache=cache)
    assert kept(day) == [corpus.ids["a1"]]
    hour = await for_name(
        conn, corpus, "alice", [hit(corpus, "a1")], cache=cache, freshness=Freshness(3600)
    )
    assert serialise(hour) == EMPTY_VERIFIED


async def evidence_end(corpus: Corpus, key: str) -> datetime:
    read_at = await corpus.rig.one(
        "SELECT e.read_at FROM assets a JOIN permission_evidence e "
        "ON e.id = a.current_evidence_id WHERE a.id = %s",
        corpus.ids[key],
    )
    assert type(read_at) is datetime
    return read_at + timedelta(seconds=WINDOW)


async def test_fresh_until_is_the_earliest_end_among_the_kept_hits(
    conn: AConn, corpus: Corpus
) -> None:
    await set_read_at(conn, corpus, "a4", datetime.now(UTC) - timedelta(hours=20))
    found = await for_name(conn, corpus, "alice", corpus_hits(corpus))
    ends = [await evidence_end(corpus, p.key) for p in corpus.verified("alice")]
    assert found.fresh_until == min(ends) == await evidence_end(corpus, "a4")
    assert (await for_name(conn, corpus, "alice", [hit(corpus, "u1")])).fresh_until is None


@pytest.mark.parametrize("cached", [False, True], ids=["no cache", "cache"])
async def test_visible_until_and_visible_agree(conn: AConn, corpus: Corpus, cached: bool) -> None:
    cache = DecisionCache(3600) if cached else None
    assert corpus.other_asset is not None
    ids = [*corpus.ids.values(), corpus.other_asset, NEVER]
    for name in SUBJECTS:
        subject = corpus.subject(name)
        scope = corpus.scope(name, corpus.source, corpus.other.source_id)
        for _ in range(2):  # the second round is served from the cache when there is one
            until = await evaluator.visible_until(
                conn, subject, scope, ids, freshness=FRESHNESS, cache=cache
            )
            shown = await evaluator.visible(
                conn, subject, scope, ids, freshness=FRESHNESS, cache=cache
            )
            assert set(until) == shown
            assert shown == {corpus.ids[p.key] for p in corpus.visible(name)} | {corpus.other_asset}
            for key in (p.key for p in corpus.visible(name)):
                assert until[corpus.ids[key]] == await evidence_end(corpus, key)


async def test_a_failing_evaluator_read_answers_like_invisible(conn: AConn, corpus: Corpus) -> None:
    failing: Any = FailingFacts(conn)
    for name in SUBJECTS:
        found = await for_name(failing, corpus, name, corpus_hits(corpus))
        assert serialise(found) == EMPTY_VERIFIED
    assert failing.failed > 0


async def test_a_failing_query_of_its_own_propagates(conn: AConn, corpus: Corpus) -> None:
    failing: Any = FailingViews(conn)
    with pytest.raises(psycopg.OperationalError):
        await for_name(failing, corpus, "alice", corpus_hits(corpus))


async def test_its_own_query_keeps_only_live_fetched_current_rows_of_the_scope(
    conn: AConn, corpus: Corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Standing rule 2, defence in depth: with an evaluator that allowed everything, the query of
    ``hit_verification`` still returns no deleted asset, no tombstone, no other revision, no
    revision that is not ``fetched``, nothing of a disabled source and nothing out of scope."""
    later = datetime.now(UTC) + timedelta(hours=1)

    async def allow_all(conn: Any, subject: Any, scope: Any, ids: Any, **kwargs: Any) -> Any:
        return dict.fromkeys(ids, later)

    monkeypatch.setattr(evaluator, "visible_until", allow_all)
    bob, scope = corpus.subject("bob"), corpus.scope("bob")
    found = await verify(conn, bob, scope, corpus_hits(corpus))
    assert corpus.ids["a1"] in kept(found)  # the stub is in force: bob is shown a1
    live = {corpus.ids[p.key] for p in PLAN if p.live and p.state == "indexed"}
    assert set(kept(found)) <= live
    for key in ("d1", "t1", "f1", "s1", "s2", "x1", "x2"):
        assert corpus.ids[key] not in kept(found), key
    assert corpus.other_asset not in kept(found)
    crossed = Hit(corpus.ids["a1"], corpus.revisions["a4"] or NEVER, "crossed")
    assert serialise(await verify(conn, bob, scope, [crossed])) == EMPTY_VERIFIED
    await set_enabled(conn, corpus.source, False)
    assert serialise(await verify(conn, bob, scope, corpus_hits(corpus))) == EMPTY_VERIFIED


# --- criterion 9: one snapshot ------------------------------------------------------------------


async def test_verification_runs_in_the_callers_read_only_snapshot(
    leak_url: str, corpus: Corpus
) -> None:
    alice, scope = corpus.subject("alice"), corpus.scope("alice")
    hits = [hit(corpus, "a1"), hit(corpus, "a4")]
    async with connect(leak_url) as conn:
        await conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        before = await verify(conn, alice, scope, hits)
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        assert kept(before) == [corpus.ids["a1"], corpus.ids["a4"]]
        async with connect(leak_url) as other:
            await revoke(other, corpus, "a1")
        assert await verify(conn, alice, scope, hits) == before
        assert conn.info.transaction_status == TransactionStatus.INTRANS
        cursor = await conn.execute("SELECT pg_current_xact_id_if_assigned() IS NULL")
        assert (await cursor.fetchone()) == (True,)
        await conn.execute("COMMIT")
        assert kept(await verify(conn, alice, scope, hits)) == [corpus.ids["a4"]]
