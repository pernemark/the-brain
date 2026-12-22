"""M12-12 criteria 3, 5 and 7: every read path hides a retired item that is not deleted; caches
miss after a retire and a reinstate; retiring deletes nothing. Real PostgreSQL, the retired
corpus of ``retired_corpus.py``; synthetic data only.

Each test reads before the retire, retires ``A`` of retire-src in a committed transaction of its
own, and reads again on a new connection, for ``alice`` and the service ``indexer``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.permissions import evaluator, hit_verification, index_terms, views
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.hit_verification import Hit
from tests.permissions.leak.retired_corpus import (
    BY_KEY,
    FRESHNESS,
    ITEMS,
    LIVE,
    RETIRED,
    RETIRED_CANARIES,
    SUBJECTS,
    AConn,
    Corpus,
    fresh_corpus,
    leaked,
    serialise,
)
from tests.permissions.leak.test_retired_related import related_outputs

pytestmark = pytest.mark.anyio

NEVER = UUID("00000000-0000-4000-8000-00000000dead")
TABLES = (
    "assets",
    "asset_revisions",
    "permission_evidence",
    "coverage_items",
    "coverage_counts",
    "content_objects",
    "relationships",
    "relationship_evidence",
)


@pytest.fixture
async def retired() -> AsyncIterator[Corpus]:
    async with fresh_corpus() as made:
        yield made


async def _connect(corpus: Corpus) -> psycopg.AsyncConnection[Any]:
    return await psycopg.AsyncConnection.connect(corpus.url, autocommit=True)


def _ids(corpus: Corpus, items: Any = ITEMS) -> list[UUID]:
    return [corpus.ids[item.key] for item in items]


async def outputs(
    conn: AConn, corpus: Corpus, name: str, cache: DecisionCache | None = None
) -> dict[str, str]:
    """Every surface of criterion 3 for ``name``, serialised."""
    subject = corpus.subject(name)
    scope = corpus.scope(subject)
    kw: dict[str, Any] = {"freshness": FRESHNESS, "cache": cache}
    out: dict[str, str] = {}
    for item in ITEMS:
        asset_id = corpus.ids[item.key]
        decided = await evaluator.decide(conn, subject, scope, asset_id, **kw)
        out[f"decide:{item.key}"] = serialise(decided)
        out[f"get:{item.key}"] = serialise(
            await views.get_asset(conn, subject, scope, asset_id, **kw)
        )
    ids = _ids(corpus)
    out["visible"] = serialise(await evaluator.visible(conn, subject, scope, ids, **kw))
    out["until"] = serialise(await evaluator.visible_until(conn, subject, scope, ids, **kw))
    for label, source in (("main", corpus.rig.source_id), ("other", corpus.other.source_id)):
        for limit in (views.MAX_LIMIT, 2):
            found = await views.visible_assets(conn, subject, scope, source, limit=limit, **kw)
            out[f"list:{label}:{limit}"] = serialise(found)
        counted = await views.visible_counts(conn, subject, scope, source, **kw)
        out[f"counts:{label}"] = serialise(counted)
    verified = await hit_verification.verify_hits(conn, subject, scope, corpus.hits(), **kw)
    out["verify"] = serialise(verified)
    terms = await index_terms.terms_for_assets(conn, ids, freshness=FRESHNESS)
    out["terms"] = serialise(terms)
    return out


async def test_decide_and_visible(retired: Corpus) -> None:
    async with await _connect(retired) as conn:
        before = {}
        for name in SUBJECTS:
            subject = retired.subject(name)
            scope = retired.scope(subject)
            decided = {
                i.key: await evaluator.decide(
                    conn, subject, scope, retired.ids[i.key], freshness=FRESHNESS
                )
                for i in ITEMS
            }
            for item in RETIRED:
                assert decided[item.key].visible, "an A item is visible while live"
            before[name] = decided
    await retired.retire()
    await retired.assert_retired_not_deleted()
    retired_ids = set(_ids(retired, RETIRED))
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            subject = retired.subject(name)
            scope = retired.scope(subject)
            for item in ITEMS:
                now = await evaluator.decide(
                    conn, subject, scope, retired.ids[item.key], freshness=FRESHNESS
                )
                if item.retired:
                    assert not now.visible
                else:
                    assert now == before[name][item.key], item.key
            for item in LIVE:  # B, the collection-less item and other-src's A
                assert before[name][item.key].visible, item.key
            ids = _ids(retired)
            shown = await evaluator.visible(conn, subject, scope, ids, freshness=FRESHNESS)
            until = await evaluator.visible_until(conn, subject, scope, ids, freshness=FRESHNESS)
            assert shown == set(_ids(retired, LIVE))
            assert set(until) == shown
            assert not shown & retired_ids


async def test_views(retired: Corpus) -> None:
    async with await _connect(retired) as conn:
        before = {name: await _view_outputs(conn, retired, name) for name in SUBJECTS}
    await retired.retire()
    await retired.assert_retired_not_deleted()
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            after = await _view_outputs(conn, retired, name)
            old = before[name]
            subject = retired.subject(name)
            scope = retired.scope(subject)
            random = await views.get_asset(conn, subject, scope, uuid.uuid4(), freshness=FRESHNESS)
            for item in ITEMS:
                if item.retired:
                    assert old[f"get:{item.key}"] is not None
                    assert serialise(after[f"get:{item.key}"]) == serialise(random)
                else:
                    assert after[f"get:{item.key}"] == old[f"get:{item.key}"]
            hidden = set(_ids(retired, RETIRED))
            full = [a for a in old["list:main"] if a.id not in hidden]
            assert len(full) < len(old["list:main"])
            assert after["list:main"] == full
            assert after["page:main"] == full[:2]
            assert after["list:other"] == old["list:other"]
            groups = {c.collection_id: c for c in after["counts:main"]}
            old_groups = {c.collection_id: c for c in old["counts:main"]}
            assert retired.collections["A"] in old_groups
            assert retired.collections["A"] not in groups
            assert groups[retired.collections["B"]] == old_groups[retired.collections["B"]]
            assert groups[None] == old_groups[None]
            assert set(groups) == {retired.collections["B"], None}
            assert after["counts:other"] == old["counts:other"]
            text = "\n".join(serialise(value) for value in after.values())
            assert not leaked(text)


async def _view_outputs(conn: AConn, corpus: Corpus, name: str) -> dict[str, Any]:
    subject = corpus.subject(name)
    scope = corpus.scope(subject)
    out: dict[str, Any] = {}
    for item in ITEMS:
        asset_id = corpus.ids[item.key]
        out[f"get:{item.key}"] = await views.get_asset(
            conn, subject, scope, asset_id, freshness=FRESHNESS
        )
    for label, source in (("main", corpus.rig.source_id), ("other", corpus.other.source_id)):
        out[f"list:{label}"] = await views.visible_assets(
            conn, subject, scope, source, limit=views.MAX_LIMIT, freshness=FRESHNESS
        )
        out[f"page:{label}"] = await views.visible_assets(
            conn, subject, scope, source, limit=2, freshness=FRESHNESS
        )
        out[f"counts:{label}"] = await views.visible_counts(
            conn, subject, scope, source, freshness=FRESHNESS
        )
    return out


async def test_verify_hits(retired: Corpus) -> None:
    async with await _connect(retired) as conn:
        before = {}
        for name in SUBJECTS:
            subject = retired.subject(name)
            found = await hit_verification.verify_hits(
                conn, subject, retired.scope(subject), retired.hits(), freshness=FRESHNESS
            )
            assert {hit.asset.id for hit in found.hits} >= set(_ids(retired, RETIRED))
            before[name] = found
    await retired.retire()
    await retired.assert_retired_not_deleted()
    hidden = set(_ids(retired, RETIRED))
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            subject = retired.subject(name)
            found = await hit_verification.verify_hits(
                conn, subject, retired.scope(subject), retired.hits(), freshness=FRESHNESS
            )
            kept = tuple(hit for hit in before[name].hits if hit.asset.id not in hidden)
            assert found.hits == kept
            assert not any(hit.asset.id in hidden for hit in found.hits)
            text = serialise(found)
            assert not leaked(text, RETIRED_CANARIES)


async def test_index_terms(retired: Corpus) -> None:
    ids = _ids(retired)
    async with await _connect(retired) as conn:
        before = await index_terms.terms_for_assets(conn, ids, freshness=FRESHNESS)
    assert set(before) == set(_ids(retired, (*RETIRED, *LIVE)))
    await retired.retire()
    await retired.assert_retired_not_deleted()
    async with await _connect(retired) as conn:
        after = await index_terms.terms_for_assets(conn, ids, freshness=FRESHNESS)
        facts = {f.asset_id: f for f in await evaluator.facts_for(conn, ids)}
    assert set(after) == set(_ids(retired, LIVE))
    for item in LIVE:
        assert after[retired.ids[item.key]] == before[retired.ids[item.key]], item.key
    for item in ITEMS:
        assert facts[retired.ids[item.key]].deleted is (item.retired or item.deleted), item.key


async def test_uniform_answer(retired: Corpus, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    await retired.retire()
    await retired.assert_retired_not_deleted()
    deleted = BY_KEY["dd"]
    assert await retired.deleted_at("dd") is not None
    texts: list[str] = []
    async with await _connect(retired) as conn:
        for name in SUBJECTS:
            targets: list[tuple[UUID, Hit[str], UUID]] = [
                (retired.ids[i.key], retired.hit(i.key), retired.collections["A"]) for i in RETIRED
            ]
            targets.append((retired.ids["dd"], retired.hit("dd"), retired.collections["D"]))
            targets.append((NEVER, Hit(NEVER, uuid.uuid4(), deleted.payload), uuid.uuid4()))
            answers = []
            for asset_id, hit, collection in targets:
                answer = await _one(conn, retired, name, asset_id, hit, collection)
                texts.extend(answer.values())
                answers.append(answer)
            assert all(answer == answers[-1] for answer in answers), answers
    text = "\n".join([*texts, *(r.getMessage() for r in caplog.records)])
    assert "retired" not in text.lower()
    assert not leaked(text)


async def _one(
    conn: AConn, corpus: Corpus, name: str, asset_id: UUID, hit: Hit[str], collection: UUID
) -> dict[str, str]:
    """Every caller-facing surface's answer for one id (not ``facts_for``)."""
    subject = corpus.subject(name)
    scope = corpus.scope(subject)
    kw: dict[str, Any] = {"freshness": FRESHNESS}
    source = corpus.rig.source_id
    listing = await views.visible_assets(conn, subject, scope, source, limit=1000, **kw)
    counts = await views.visible_counts(conn, subject, scope, source, **kw)
    verified = await hit_verification.verify_hits(conn, subject, scope, [hit], **kw)
    shown = await evaluator.visible(conn, subject, scope, [asset_id], **kw)
    until = await evaluator.visible_until(conn, subject, scope, [asset_id], **kw)
    return {
        "visible": serialise(shown),
        "until": serialise(until),
        "get": serialise(await views.get_asset(conn, subject, scope, asset_id, **kw)),
        "list": serialise([a for a in listing if a.id == asset_id]),
        "counts": serialise([c for c in counts if c.collection_id == collection]),
        "verify": serialise(verified),
        "terms": serialise(await index_terms.terms_for_assets(conn, [asset_id], **kw)),
    }


async def test_cache_misses_after_retire_and_reinstate(retired: Corpus) -> None:
    cache = DecisionCache(3600)
    asset_id = retired.ids["ar"]
    subject = retired.subject("alice")
    scope = retired.scope(subject)
    kw: dict[str, Any] = {"freshness": FRESHNESS, "cache": cache}

    async def seen(conn: AConn) -> tuple[bool, bool, bool]:
        decided = await evaluator.decide(conn, subject, scope, asset_id, **kw)
        shown = await evaluator.visible(conn, subject, scope, [asset_id], **kw)
        hits = [retired.hit("ar")]
        verified = await hit_verification.verify_hits(conn, subject, scope, hits, **kw)
        return decided.visible, asset_id in shown, len(verified.hits) == 1

    async with await _connect(retired) as conn:
        assert await seen(conn) == (True, True, True)
        assert len(cache) > 0
        await retired.retire()
        await retired.assert_retired_not_deleted()
        assert await seen(conn) == (False, False, False)
        assert await retired.reinstate() is True
        assert await seen(conn) == (True, True, True)


async def _contents(corpus: Corpus) -> dict[str, list[str]]:
    found = {}
    for table in TABLES:
        rows = await corpus.rows(f"SELECT * FROM {table}")
        found[table] = sorted(repr(row) for row in rows)
    return found


async def _every_output(corpus: Corpus) -> dict[str, str]:
    async with await _connect(corpus) as conn:
        out = {}
        for name in SUBJECTS:
            for key, value in (await outputs(conn, corpus, name)).items():
                out[f"{name}:{key}"] = value
        for key, value in (await related_outputs(conn, corpus)).items():
            out[f"related:{key}"] = value
    return out


async def test_retire_deletes_nothing(retired: Corpus) -> None:
    contents = await _contents(retired)
    assert all(contents[table] for table in TABLES), "every table holds rows"
    surfaces = await _every_output(retired)
    await retired.retire()
    await retired.assert_retired_not_deleted()
    assert await _contents(retired) == contents
    assert await _every_output(retired) != surfaces  # the retire is seen
    assert await retired.reinstate() is True
    assert await _contents(retired) == contents
    assert await _every_output(retired) == surfaces
