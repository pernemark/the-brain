"""Leak suite of the revision facts and the partial sources (M10-11 criterion 11, M10-17
criterion 9). Real PostgreSQL, the corpus of ``corpus.py``; synthetic data only.

Every asset of the corpus, and the other source's, is given an older fetched revision whose
``source_revision`` and link carry ``OLDNAME-CANARY-<n>`` and which was public when it was the
current one, so that only the evidence of now can hide it. It is given a second one,
``OLDLOCK-CANARY-<n>``, which nobody of the suite could read. Nothing of an asset the caller may
not see, nothing of the second revision, and no word of why, may appear in an answer or in a log
record."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.permissions import collection_states
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.revision_facts import UNAVAILABLE
from tests.permissions.leak.corpus import (
    OTHER_SOURCE_CANARY,
    PLAN,
    STALE_PATH_CANARY,
    SUBJECTS,
    Corpus,
)
from tests.permissions.leak.harness import (
    EMPTY_ASSET,
    EMPTY_FACTS,
    EMPTY_NOTES,
    NEVER,
    AConn,
    CountingConnection,
    assert_no_canary,
    current_facts,
    noted,
    pinned_facts,
    planned,
    serialise,
)
from tests.permissions.leak.test_catalog_leaks import unanswered_pairs
from tests.permissions.leak.test_evaluation_leaks import FailingFacts
from tests.permissions.support import set_enabled

pytestmark = pytest.mark.anyio
UNREADABLE = serialise(UNAVAILABLE)
NUMBERS = {**{p.key: p.n for p in PLAN}, "other": 21}


NOBODY = "fake:team/nobody-of-the-suite"


def old_name(key: str) -> str:
    return f"OLDNAME-CANARY-{NUMBERS[key]:03d}"


def locked_name(key: str) -> str:
    return f"OLDLOCK-CANARY-{NUMBERS[key]:03d}"


@pytest.fixture
async def old(conn: AConn, corpus: Corpus) -> dict[str, UUID]:
    """The older fetched revisions of every asset; the asset ids by key, the other's included."""
    assert corpus.other_asset is not None
    targets = {**corpus.ids, "other": corpus.other_asset}
    for key, asset_id in targets.items():
        for name, readers in ((old_name(key), "public"), (locked_name(key), NOBODY)):
            await conn.execute(
                "WITH r AS (INSERT INTO asset_revisions (asset_id, source_revision, content_hash, "
                "canonical_url, crawl_status, evidence_id, fetched_at) SELECT id, %s, %s, %s, "
                "'fetched', current_evidence_id, now() - interval '9 days' FROM assets "
                "WHERE id = %s RETURNING asset_id, id) "
                "INSERT INTO permission_evidence (asset_id, status, principals, read_at, "
                "revision_id) SELECT asset_id, 'known', ARRAY[%s], now() - interval '9 days', id "
                "FROM r",
                (name, "cd" * 32, f"https://e.test/{name}", asset_id, readers),
            )
    return targets


def hidden_canaries(corpus: Corpus, name: str) -> list[str]:
    shown = {p.key for p in corpus.verified(name)}
    return [
        *corpus.invisible_canaries(name),
        *(old_name(key) for key in NUMBERS if key not in shown),
        *(locked_name(key) for key in NUMBERS),
        NOBODY,
    ]


async def outputs(
    conn: Any, corpus: Corpus, name: str, old: dict[str, UUID], cache: DecisionCache | None = None
) -> dict[str, str]:
    """Every answer to ``name``: one batch over every id, and per asset its two older revisions
    and the current one, an unknown one and one of another asset."""
    subject, scope = corpus.subject(name), corpus.scope(name)
    out = {"facts": await current_facts(conn, subject, scope, [*old.values(), NEVER], cache)}
    for key, asset_id in {**old, "never": NEVER}.items():
        out[f"one:{key}"] = await current_facts(conn, subject, scope, [asset_id], cache)
        foreign = old_name("a3" if key != "a3" else "a4")
        asked = {
            "old": old_name(key) if key in NUMBERS else "gone",
            "locked": locked_name(key) if key in NUMBERS else "gone",
            "now": corpus.names.get(key, "none"),
            "unknown": "UNKNOWN-REVISION",
            "foreign": foreign,
        }
        for which, text in asked.items():
            out[f"{which}:{key}"] = await pinned_facts(conn, subject, scope, asset_id, text, cache)
    sources = [corpus.source, corpus.other.source_id, NEVER]
    out["notes"] = await noted(conn, subject, scope, sources)
    return out


@pytest.mark.parametrize("name", SUBJECTS)
@pytest.mark.parametrize("cached", [False, True], ids=["no cache", "cache"])
async def test_no_canary_and_one_answer_per_kind(
    conn: AConn, corpus: Corpus, old: dict[str, UUID], name: str, cached: bool
) -> None:
    cache = DecisionCache(3600) if cached else None
    for _ in range(2 if cached else 1):
        found = await outputs(conn, corpus, name, old, cache)
        assert_no_canary("\n".join(found.values()), hidden_canaries(corpus, name))
        for shown in corpus.verified(name):  # the assertion is not vacuous
            assert shown.canary in found["facts"]
            assert old_name(shown.key) in found[f"old:{shown.key}"]
            assert corpus.names[shown.key] in found[f"now:{shown.key}"]
            for which in ("locked", "unknown", "foreign"):
                assert found[f"{which}:{shown.key}"] == UNREADABLE, (which, shown.key)
        visible = {p.key for p in corpus.visible(name)}
        fetched = {p.key for p in corpus.verified(name)}
        assert visible > fetched or name == "bob"
        for key in visible - fetched:  # visible, its current revision not fetched or none
            assert found[f"one:{key}"] == EMPTY_FACTS, key
            for which in ("old", "locked", "now", "unknown", "foreign"):
                assert found[f"{which}:{key}"] == UNREADABLE, (which, key)
        for key in {*old, "never"} - visible:
            assert found[f"one:{key}"] == EMPTY_FACTS, key
            for which in ("old", "locked", "now", "unknown", "foreign"):
                assert found[f"{which}:{key}"] == EMPTY_ASSET, (which, key)
        assert found["notes"] == EMPTY_NOTES  # nothing of the source out of scope


async def test_a_disabled_source_and_a_retired_collection_leave_the_same_answers(
    conn: AConn, corpus: Corpus, old: dict[str, UUID]
) -> None:
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    a1, a4 = corpus.ids["a1"], corpus.ids["a4"]
    assert old_name("a1") in await pinned_facts(conn, subject, scope, a1, old_name("a1"))
    await collection_states.retire(conn, corpus.collections["c1"])
    for text in (old_name("a1"), corpus.names["a1"], "UNKNOWN-REVISION"):
        assert await pinned_facts(conn, subject, scope, a1, text) == EMPTY_ASSET
    assert await current_facts(conn, subject, scope, [a1]) == EMPTY_FACTS
    assert planned("a4").canary in await current_facts(conn, subject, scope, [a1, a4])
    await set_enabled(conn, corpus.source, False)
    found = await outputs(conn, corpus, "alice", old)
    notes = found.pop("notes")
    assert set(found.values()) == {EMPTY_ASSET, EMPTY_FACTS}
    assert notes == EMPTY_NOTES


async def test_the_partial_note_names_only_sources_of_the_scope(
    conn: AConn, corpus: Corpus
) -> None:
    await conn.execute(
        "UPDATE coverage_sources SET partial = true WHERE source_id = ANY(%s)",
        ([corpus.source, corpus.other.source_id],),
    )
    asked = [corpus.source, corpus.other.source_id, NEVER]
    for name in SUBJECTS:
        text = await noted(conn, corpus.subject(name), corpus.scope(name), asked)
        assert str(corpus.source) in text
        assert_no_canary(text, [str(corpus.other.source_id), str(NEVER)])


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
async def test_a_refused_pair_reads_nothing(
    conn: AConn, corpus: Corpus, old: dict[str, UUID], case: str
) -> None:
    subject, scope = unanswered_pairs(corpus)[case]
    counting: Any = CountingConnection(conn)
    a3 = corpus.ids["a3"]  # public
    assert await current_facts(counting, subject, scope, [a3]) == EMPTY_FACTS
    assert await pinned_facts(counting, subject, scope, a3, old_name("a3")) == EMPTY_ASSET
    assert await noted(counting, subject, scope, [corpus.source]) == EMPTY_NOTES
    assert counting.statements == 0


@pytest.mark.parametrize("name", SUBJECTS)
@pytest.mark.parametrize("failing", [False, True], ids=["ok", "evaluator fails"])
async def test_no_log_record_says_anything(
    conn: AConn,
    corpus: Corpus,
    old: dict[str, UUID],
    caplog: pytest.LogCaptureFixture,
    name: str,
    failing: bool,
) -> None:
    asked: Any = FailingFacts(conn) if failing else conn
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        found = await outputs(asked, corpus, name, old)
    if failing:  # the evaluator's fixed line is captured; every answer is the invisible one
        assert "permission facts unavailable: OperationalError" in caplog.text
        assert set(found.values()) == {EMPTY_ASSET, EMPTY_FACTS, EMPTY_NOTES}
    text = "\n".join([caplog.text, *(repr(vars(record)) for record in caplog.records)])
    secret = [f"{kind}-CANARY" for kind in ("LEAK", "REASON", "OLDNAME", "OLDLOCK")]
    secret += [NOBODY]
    secret += [corpus.rig.principal(group) for group in ("readers", "editors", "admins")]
    secret += [planned(p.key).path for p in PLAN]
    secret += [*corpus.names.values(), "UNKNOWN-REVISION", STALE_PATH_CANARY, OTHER_SOURCE_CANARY]
    assert_no_canary(text, secret)


async def test_a_random_id_answers_like_an_invisible_asset(
    conn: AConn, corpus: Corpus, old: dict[str, UUID]
) -> None:
    subject, scope = corpus.subject("alice"), corpus.scope("alice")
    answers = {
        await pinned_facts(conn, subject, scope, asset_id, old_name("a2"))
        for asset_id in (uuid4(), corpus.ids["a2"], corpus.ids["d1"], old["other"])
    }
    assert answers == {EMPTY_ASSET}
