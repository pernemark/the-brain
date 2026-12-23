"""M09-9 criteria 2 to 9: the ``infer_relationships`` job.

Real PostgreSQL, the fake content store, extractor and embedder, synthetic documents and claims.
"""

from __future__ import annotations

import ast
import contextlib
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

import brain
from brain.config import Settings
from brain.core.embeddings import EmbeddingsFailed
from brain.core.engine_env import Env
from brain.relationships import (
    co_reference,
    embedding_inference,
    infer_job,
    store,
    traversal,
)
from brain.relationships import inference_calc as calc
from brain.testing import services
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.postgres import temporary_database
from brain.worker import registry
from tests.extraction.job_support import OTHER, Adapter, document
from tests.relationships.inference_world import (
    OTHER_TOPIC,
    TOPIC,
    TOPIC_TOO,
    InferWorld,
    digest_of,
    embedder,
    line,
    stored_cosine,
)
from tests.relationships.support import (
    ALICE,
    EDITORS,
    FRESHNESS,
    READERS,
    TOM,
    claim,
    grant,
    scope_for,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def world() -> Iterator[InferWorld]:
    with temporary_database(services.database_url()) as url:
        yield InferWorld(url)


Doc = tuple[UUID, UUID]


async def docs(world: InferWorld, source: UUID, **texts: str) -> dict[str, Doc]:
    made = {name: await world.doc(source, name, text) for name, text in texts.items()}
    await world.extract(source)
    return made


def key(doc: Doc) -> str:
    return f"asset:{doc[0]}"


# ---- criterion 2: co_reference -------------------------------------------------------------

T = [f"url:example.test/{n}" for n in range(1, 5)]


async def test_co_reference_candidates(world: InferWorld) -> None:
    first, second = await world.source(), await world.source()
    a = await world.doc(first, "a")
    b = await world.doc(second, "b")
    c = await world.doc(second, "c")
    await world.names(*a, *T)
    await world.names(*b, *T[:3])
    await world.names(*c, T[0])
    await world.infer(first, None)
    ((evidence_anchor,),) = await world.rows(
        "SELECT e.anchor FROM relationship_evidence e JOIN relationships r "
        "ON r.id = e.relationship_id WHERE r.subject_asset_id = %s AND e.method = 'link' "
        "AND r.object_key = ANY(%s) ORDER BY e.id LIMIT 1",
        a[0],
        T[:3],
    )
    assert await world.candidates(a[0]) == [
        (key(b), "co_reference", 0.75, "candidate", None, evidence_anchor)
    ]


async def test_co_reference_ignores_inferred_evidence(world: InferWorld) -> None:
    source = await world.source()
    a = await world.doc(source, "a")
    b = await world.doc(source, "b")
    await world.names(*a, "url:example.test/own")
    await world.names(*b, "url:example.test/x1", "url:example.test/x2", "url:example.test/own")
    for method in ("co_reference", "embedding"):
        await world.say(
            *a,
            claim(a[0], "url:example.test/x1", method=method),
            claim(a[0], "url:example.test/x2", method=method),
            method=method,
        )
    await world.infer(source, None)
    assert await world.candidates(a[0]) == []
    found = await world.inference(a[1])
    assert found is not None
    assert found[2] == digest_of(["url:example.test/own"])


async def test_co_reference_skips_common_targets(
    world: InferWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(co_reference, "MAX_TARGET_FANIN", 3)
    source = await world.source()
    common = ["url:example.test/common1", "url:example.test/common2"]
    rare = ["url:example.test/rare1", "url:example.test/rare2"]
    a = await world.doc(source, "a")
    b = await world.doc(source, "b")
    e = await world.doc(source, "e")
    await world.names(*a, *common, *rare)
    await world.names(*b, *common)
    await world.names(*e, *rare, *common)
    for name in ("c", "d"):
        await world.names(*await world.doc(source, name), *common)
    await world.infer(source, None)
    # The common targets count neither as shared nor in the union.
    assert [(r[0], r[2]) for r in await world.candidates(a[0])] == [(key(e), 1.0)]


async def test_subject_is_never_its_own_object(world: InferWorld) -> None:
    source = await world.source()
    a = (await docs(world, source, a=TOPIC))["a"]
    await world.names(*a, T[0], T[1])
    await world.infer(source, embedder())
    assert await world.candidates(a[0]) == []


async def test_co_reference_minimum_score(world: InferWorld) -> None:
    source = await world.source()
    a = await world.doc(source, "a")
    at_minimum = await world.doc(source, "at")
    below = await world.doc(source, "below")
    extra = [f"url:example.test/only{n}" for n in range(9)]
    await world.names(*a, T[0], T[1])
    await world.names(*at_minimum, T[0], T[1], *extra[:8])  # 2 of 10
    await world.names(*below, T[0], T[1], *extra)  # 2 of 11
    await world.infer(source, None)
    assert [(r[0], r[2]) for r in await world.candidates(a[0])] == [(key(at_minimum), 0.2)]


async def test_co_reference_reads_current_evidence_of_objects(
    world: InferWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(co_reference, "MAX_TARGET_FANIN", 2)  # history subjects would exceed it
    mine, theirs = await world.source(), await world.source()
    a = await world.doc(mine, "a")
    await world.names(*a, T[0], T[1])
    # Evidence of a method the new revision does not record stays on the history revision.
    old = [f"url:example.test/old{n}" for n in range(6)]
    shares_now = await world.doc(theirs, "now")
    shared_before = await world.doc(theirs, "before")
    await world.names(*shares_now, *old)
    await world.names(*await world.doc(theirs, "keeper"), *old)  # they are current targets
    await world.names(*shared_before, T[0], T[1])
    for name, targets in (("now", T[:2]), ("before", T[2:])):
        newer = await world.doc(theirs, name, "changed")
        await world.say(
            *newer,
            *(claim(newer[0], t, method="issue_key") for t in targets),
            method="issue_key",
        )
    await world.infer(mine, None)
    assert [(r[0], r[2]) for r in await world.candidates(a[0])] == [(key(shares_now), 1.0)]


async def test_a_common_target_only_the_object_names_is_left_out(
    world: InferWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(co_reference, "MAX_TARGET_FANIN", 3)
    mine, theirs = await world.source(), await world.source()
    a = await world.doc(mine, "a")
    b = await world.doc(theirs, "b")
    common = "url:example.test/common"
    await world.names(*a, T[0], T[1])
    await world.names(*b, T[0], T[1], common)
    for name in ("c", "d", "e"):
        await world.names(*await world.doc(theirs, name), common)
    await world.infer(mine, None)
    assert [(r[0], r[2]) for r in await world.candidates(a[0])] == [(key(b), 1.0)]


# ---- criterion 3: embedding ----------------------------------------------------------------


async def test_embedding_candidates(world: InferWorld) -> None:
    source = await world.source()
    a = await world.doc(source, "a", TOPIC, "alpha")
    b = await world.doc(source, "b", TOPIC_TOO, "alpha")
    c = await world.doc(source, "c", OTHER_TOPIC)
    await world.extract(source)
    model = embedder()
    await world.infer(source, model)
    score = stored_cosine(f"{TOPIC}\nalpha", f"{TOPIC_TOO}\nalpha")
    assert 0.75 <= score < 1.0
    assert await world.candidates(a[0]) == [
        (key(b), "embedding", score, "candidate", model.space.key, line(1))
    ]
    assert await world.keys(b[0], "embedding") == {key(a)}
    assert await world.candidates(c[0]) == []
    assert [(r[0], r[1]) for r in await world.vectors()] == sorted(
        (d[1], model.space.key) for d in (a, b, c)
    )


async def test_text_is_cut_to_the_embedder_limit(world: InferWorld) -> None:
    source = await world.source()
    a = await world.doc(source, "a", TOPIC, OTHER_TOPIC)
    b = await world.doc(source, "b", TOPIC)
    await world.extract(source)
    model = embedder()
    model.max_text_chars = len(TOPIC)
    await world.infer(source, model)
    ((found, score),) = [(r[0], r[2]) for r in await world.candidates(a[0])]
    assert found == key(b)
    assert score == pytest.approx(1.0)


async def test_no_vector_without_text_or_record(world: InferWorld) -> None:
    source = await world.source()
    plain = (await docs(world, source, plain=TOPIC))["plain"]
    blank = await world.add(source, "blank", b"layout lines\n")
    failed = await world.add(source, "failed", b"fail corrupt\n")
    await world.extract(source)
    unextracted = await world.doc(source, "late", TOPIC)
    unclaimed = await world.doc(source, "other", TOPIC, media_type=OTHER)
    await world.names(*unextracted, T[0], T[1])
    await world.names(*plain, T[0], T[1])
    await world.infer(source, embedder())
    assert [r[0] for r in await world.vectors()] == [plain[1]]
    assert await world.keys(unextracted[0], "embedding") == set()
    assert await world.keys(unextracted[0], "co_reference") == {key(plain)}
    assert await world.inferred() == {d[1] for d in (plain, blank, failed, unextracted, unclaimed)}


async def test_top_k_and_threshold_over_a_corpus(world: InferWorld) -> None:
    others, own = await world.source(), await world.source()
    base = [f"word{n}" for n in range(20)]
    texts = {}
    for n in range(50):
        replaced = n % 10
        words = base[: 20 - replaced] + [f"only{n}x{i}" for i in range(replaced)]
        texts[f"d{n:02}"] = " ".join(words)
    corpus = await docs(world, others, **texts)
    a = (await docs(world, own, a=" ".join(base)))["a"]
    await world.infer(others, embedder())
    await world.infer(own, embedder())
    scored = [(stored_cosine(" ".join(base), texts[n]), doc[0]) for n, doc in corpus.items()]
    above = sorted((x for x in scored if x[0] >= 0.75), key=lambda x: (-x[0], x[1]))
    assert len(above) > calc.MAX_CANDIDATES
    assert len(above) < len(scored)
    found = await world.candidates(a[0], "embedding")
    assert {(r[0], r[2]) for r in found} == {
        (f"asset:{asset}", score) for score, asset in above[: calc.MAX_CANDIDATES]
    }


async def test_a_pair_just_below_the_threshold_is_no_candidate(world: InferWorld) -> None:
    base = [f"word{n}" for n in range(30)]
    near = " ".join(base[:22] + [f"new{n}" for n in range(8)])
    assert 0.7 <= stored_cosine(" ".join(base), near) < 0.75
    source = await world.source()
    made = await docs(world, source, a=" ".join(base), b=near)
    await world.infer(source, embedder())
    assert len(await world.vectors()) == 2
    for doc in made.values():
        assert await world.candidates(doc[0]) == []


async def test_the_scan_reads_every_page(
    world: InferWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embedding_inference, "PAGE", 2)
    monkeypatch.setattr(infer_job, "PAGE", 2)
    source = await world.source()
    made = await docs(world, source, **{f"d{n}": TOPIC for n in range(5)})
    await world.infer(source, embedder())
    for doc in made.values():
        assert await world.keys(doc[0], "embedding") == {key(o) for o in made.values() if o != doc}


async def _four(world: InferWorld) -> tuple[UUID, dict[str, Doc]]:
    source = await world.source()
    return source, await docs(world, source, a=TOPIC, b=TOPIC, c=TOPIC, d=TOPIC)


async def test_comparison_bound_leaves_subjects_pending(
    world: InferWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(infer_job, "MAX_COMPARISONS", 4)  # one scan compares three
    source, made = await _four(world)
    model = embedder()
    await world.infer(source, model)
    assert len(await world.inferred()) == 2
    await world.infer(source, model)
    assert await world.inferred() == {doc[1] for doc in made.values()}


async def test_bound_below_one_scan_still_progresses(
    world: InferWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(infer_job, "MAX_COMPARISONS", 1)
    monkeypatch.setattr(embedding_inference, "PAGE", 1)
    source, made = await _four(world)
    model = embedder()
    for runs in range(1, 5):
        await world.infer(source, model)
        assert len(await world.inferred()) == runs
    for doc in made.values():
        assert len(await world.candidates(doc[0], "embedding")) == 3


async def test_vectors_of_another_space_are_ignored(world: InferWorld) -> None:
    near, mine = await world.source(), await world.source()
    b = (await docs(world, near, b=TOPIC))["b"]
    await world.infer(near, embedder("2"))
    a = (await docs(world, mine, a=TOPIC))["a"]
    await world.infer(mine, embedder())
    assert {r[1] for r in await world.vectors()} == {embedder().space.key, embedder("2").space.key}
    assert await world.candidates(a[0]) == []
    assert await world.keys(b[0], "embedding") == set()


# ---- criterion 4: current revisions of live assets -----------------------------------------


async def test_only_current_fetched_live_revisions(world: InferWorld) -> None:
    source = await world.source()
    old = await world.doc(source, "changed", TOPIC)
    gone = await world.doc(source, "gone", TOPIC)
    await world.extract(source)
    for doc in (old, gone):
        await world.names(*doc, T[0], T[1])
    new = await world.doc(source, "changed", TOPIC)
    a = await world.doc(source, "a", TOPIC)
    await world.names(*a, T[0], T[1])
    await world.delete(source, "gone")
    for status in ("failed", "denied", "skipped"):
        await world.add(source, status, status=status)
    await world.extract(source)
    await world.infer(source, embedder())
    assert await world.inferred() == {new[1], a[1]}
    assert {r[0] for r in await world.vectors()} == {new[1], a[1]}
    assert await world.keys(a[0], "embedding") == {key(new)}
    # The history revision's and the deleted asset's targets are not read.
    assert await world.keys(a[0], "co_reference") == set()


async def test_deleted_object_with_vector_is_not_a_candidate(world: InferWorld) -> None:
    source = await world.source()
    made = await docs(world, source, a=TOPIC, b=TOPIC)
    model = embedder()
    await world.infer(source, model)
    a, b = made["a"], made["b"]
    assert await world.keys(a[0], "embedding") == {key(b)}
    await world.delete(source, "b")
    changed = await world.doc(source, "a", TOPIC, "alpha")
    await world.extract(source)
    await world.infer(source, model)
    assert await world.inference(changed[1]) is not None
    assert await world.candidates(a[0]) == []
    assert b[1] in {r[0] for r in await world.vectors()}


async def test_a_history_revision_with_a_vector_is_never_an_object(world: InferWorld) -> None:
    theirs, mine = await world.source(), await world.source()
    b = (await docs(world, theirs, b=TOPIC))["b"]
    model = embedder()
    await world.infer(theirs, model)
    newer = await world.add(theirs, "b", b"layout lines\n")
    await world.extract(theirs)
    assert newer[1] != b[1]
    a = (await docs(world, mine, a=TOPIC))["a"]
    await world.infer(mine, model)
    assert b[1] in {r[0] for r in await world.vectors()}  # the history vector is still there
    assert await world.candidates(a[0]) == []


async def test_stale_subject_writes_no_inference_row(world: InferWorld) -> None:
    source = await world.source()
    a = await world.doc(source, "a")
    b = await world.doc(source, "b")
    await world.names(*a, T[0], T[1])
    await world.names(*b, T[0], T[1])
    new: list[Doc] = []

    async def change() -> None:
        new.append(await world.doc(source, "a", "changed"))

    # Only A is left on this source, so the hook fires after A's targets are read.
    other = await world.source()
    await world.execute("UPDATE assets SET source_id = %s WHERE id = %s", other, b[0])
    world.hooked.after = change
    await world.infer(source, None)
    assert new
    assert await world.inference(a[1]) is None
    assert await world.candidates(a[0]) == []
    await world.names(*new[0], T[0], T[1])
    await world.infer(source, None)
    assert await world.inference(new[0][1]) is not None
    assert await world.keys(a[0], "co_reference") == {key(b)}


# ---- criterion 5: idempotent and level-triggered -------------------------------------------


async def _two_methods(world: InferWorld) -> tuple[UUID, Doc, Doc]:
    source = await world.source()
    made = await docs(world, source, a=TOPIC, b=TOPIC_TOO)
    a, b = made["a"], made["b"]
    await world.names(*a, T[0], T[1])
    await world.names(*b, T[0], T[1])
    return source, a, b


async def test_a_second_run_writes_and_embeds_nothing(world: InferWorld) -> None:
    source, a, _ = await _two_methods(world)
    model = embedder()
    await world.infer(source, model)
    assert {r[1] for r in await world.candidates(a[0])} == {"co_reference", "embedding"}
    before, calls = await world.snapshot(), list(model.calls)
    await world.infer(source, model)
    assert await world.snapshot() == before
    assert model.calls == calls == [(1, "document")] * 2


async def test_a_new_revision_is_inferred_again(world: InferWorld) -> None:
    source, a, b = await _two_methods(world)
    model = embedder()
    await world.infer(source, model)
    new = await world.doc(source, "a", TOPIC, "alpha")
    await world.extract(source)
    await world.infer(source, model)
    assert await world.inference(new[1]) is not None
    assert await world.keys(a[0], "embedding") == {key(b)}
    assert await world.keys(a[0], "co_reference") == set()  # the new revision names nothing


async def test_a_new_space_reinfers_every_subject(world: InferWorld) -> None:
    source, a, b = await _two_methods(world)
    await world.infer(source, embedder())
    second = embedder("2")
    await world.infer(source, second)
    for doc, other in ((a, b), (b, a)):
        found = await world.inference(doc[1])
        assert found is not None
        assert found[0] == second.space.key
        rows = await world.candidates(doc[0], "embedding")
        assert [(r[0], r[4]) for r in rows] == [(key(other), second.space.key)]


async def test_a_new_method_version_reinfers_every_subject(
    world: InferWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, a, b = await _two_methods(world)
    model = embedder()
    await world.infer(source, model)
    monkeypatch.setattr(infer_job, "METHOD_VERSION", 4)
    await world.infer(source, model)
    for doc in (a, b):
        found = await world.inference(doc[1])
        assert found is not None
        assert found[3] == 4


async def test_no_embedder_removes_embedding_evidence(world: InferWorld) -> None:
    source, a, b = await _two_methods(world)
    await world.infer(source, embedder())
    assert await world.keys(a[0], "embedding") == {key(b)}
    await world.infer(source, None)
    assert await world.keys(a[0], "embedding") == set()
    assert await world.keys(a[0], "co_reference") == {key(b)}
    found = await world.inference(a[1])
    assert found is not None
    assert found[0] is None


async def test_explicit_evidence_change_reinfers_subject(world: InferWorld) -> None:
    mine, theirs = await world.source(), await world.source()
    a = await world.doc(mine, "a")
    b = await world.doc(theirs, "b")
    target = await world.doc(theirs, "target")
    await world.names(*b, T[0], T[1])
    await world.infer(mine, None)
    assert await world.candidates(a[0]) == []
    await world.names(*a, T[0], T[1])
    await world.infer(mine, None)
    assert await world.keys(a[0], "co_reference") == {key(b)}
    # A resolve of one of A's keys to an asset B also names.
    c = await world.doc(mine, "c")
    d = await world.doc(theirs, "d")
    await world.say(*d, claim(d[0], "url:example.test/d", line=1, obj=target[0]), claim(d[0], T[2]))
    await world.names(*c, "url:example.test/c", T[2])
    await world.infer(mine, None)
    assert await world.candidates(c[0]) == []
    async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
        await store.resolve(conn, "url:example.test/c", target[0])
    await world.infer(mine, None)
    assert await world.keys(c[0], "co_reference") == {key(d)}


async def test_targets_digest_is_stable(world: InferWorld) -> None:
    ((provider, collate),) = await world.rows(
        "SELECT datlocprovider::text, datcollate FROM pg_database "
        "WHERE datname = current_database()"
    )
    # A bytewise database would pass the order case vacuously.
    assert collate not in ("C", "POSIX")
    assert provider in ("c", "i")
    assert await world.rows("SELECT 'a:B'::text < 'a:a'::text") == [(False,)]
    source = await world.source()
    nothing = await world.doc(source, "nothing")
    twice = await world.doc(source, "twice")
    resolved = await world.doc(source, "resolved")
    ordered = await world.doc(source, "ordered")
    peer = await world.doc(source, "peer")
    await world.say(
        *twice,
        claim(twice[0], T[0], predicate="links_to"),
        claim(twice[0], T[0], predicate="mentions"),
    )
    await world.say(
        *resolved,
        claim(resolved[0], T[1], obj=peer[0]),
        claim(resolved[0], T[2], obj=peer[0]),
    )
    await world.names(*ordered, "a:B", "a:a")
    await world.names(*peer, "a:B", "a:a")
    expected = {
        nothing: [],
        twice: [T[0]],
        resolved: [key(peer), key(peer)],
        ordered: ["a:B", "a:a"],
        peer: ["a:B", "a:a"],
    }
    await world.infer(source, None)
    for doc, targets in expected.items():
        found = await world.inference(doc[1])
        assert found is not None, targets
        assert found[2] == digest_of(targets), targets
    assert await world.keys(ordered[0], "co_reference") == {key(peer)}
    before = await world.snapshot()
    await world.infer(source, None)
    assert await world.snapshot() == before
    # A second predicate for a target already there changes nothing.
    await world.say(
        *ordered,
        claim(ordered[0], "a:B", line=1),
        claim(ordered[0], "a:a", line=2),
        claim(ordered[0], "a:a", predicate="mentions"),
    )
    stamp = await world.inference(ordered[1])
    await world.infer(source, None)
    assert await world.inference(ordered[1]) == stamp
    # Removing all explicit evidence does, and takes the candidates with it.
    await world.say(*ordered)
    await world.infer(source, None)
    assert await world.candidates(ordered[0]) == []
    found = await world.inference(ordered[1])
    assert found is not None
    assert found[2] == digest_of([])


async def test_digest_matches_scored_targets(world: InferWorld) -> None:
    mine, theirs = await world.source(), await world.source()
    a = await world.doc(mine, "a")
    b = await world.doc(theirs, "b")
    await world.names(*a, T[0])
    await world.names(*b, T[0], T[1])

    async def commit() -> None:
        await world.names(*a, T[0], T[1])

    world.hooked.after = commit
    await world.infer(mine, None)
    assert world.hooked.after is None
    found = await world.inference(a[1])
    assert found is not None
    assert found[2] == digest_of([T[0]])
    assert await world.candidates(a[0]) == []
    await world.infer(mine, None)
    assert await world.keys(a[0], "co_reference") == {key(b)}


async def test_a_changed_score_replaces_the_stored_one(world: InferWorld) -> None:
    mine, theirs = await world.source(), await world.source()
    a = await world.doc(mine, "a")
    b = await world.doc(theirs, "b")
    await world.names(*a, T[0], T[1])
    await world.names(*b, T[0], T[1])
    await world.infer(mine, None)
    ((evidence,),) = await world.rows(
        "SELECT id FROM relationship_evidence WHERE method = 'co_reference'"
    )
    async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
        await store.set_review(conn, evidence, "confirmed")
    await world.names(*a, T[0], T[1], T[2])
    await world.infer(mine, None)
    ((found, _, score, status, _, _),) = await world.candidates(a[0])
    assert (found, status) == (key(b), "confirmed")
    assert score == pytest.approx(2 / 3)


async def test_new_extraction_reinfers_subject(world: InferWorld) -> None:
    source = await world.source()
    plain = (await docs(world, source, plain=TOPIC))["plain"]
    late = await world.doc(source, "late", TOPIC, media_type=OTHER)
    broken = await world.doc(source, "broken", TOPIC, media_type="text/x-broken")
    failing = Adapter("broken", essences=("text/x-broken",), fails="corrupt")
    await world.extract(source, Adapter(), failing)
    model = embedder()
    await world.infer(source, model)
    assert [r[0] for r in await world.vectors()] == [plain[1]]
    found = await world.inference(late[1])
    assert found is not None
    assert found[1] is None
    # no_extractor turns into extracted, and failed into extracted.
    added = Adapter("added", essences=(OTHER,))
    fixed = Adapter("broken", "2", essences=("text/x-broken",))
    await world.extract(source, Adapter(), added, fixed)
    await world.infer(source, model)
    assert {r[0] for r in await world.vectors()} == {plain[1], late[1], broken[1]}
    assert await world.keys(late[0], "embedding") == {key(plain), key(broken)}
    assert await world.keys(broken[0], "embedding") == {key(plain), key(late)}
    # A re-versioned adapter gives a new record: the vector is made again.
    before = {r[0]: (r[2], r[3]) for r in await world.vectors()}
    calls = len(model.calls)

    class Rewritten(Adapter):
        async def extract(self, request: Any) -> Any:
            changed = type(request)(document(OTHER_TOPIC), request.media_type)
            return await super().extract(changed)

    newer = Rewritten("added", "2", essences=(OTHER,))
    await world.extract(source, Adapter(), newer, fixed)
    await world.infer(source, model)
    after = {r[0]: (r[2], r[3]) for r in await world.vectors()}
    assert after[late[1]][0] != before[late[1]][0]
    assert after[late[1]][1] != before[late[1]][1]
    assert after[plain[1]] == before[plain[1]]
    assert len(model.calls) == calls + 1
    assert await world.candidates(late[0]) == []


async def test_a_record_that_stops_being_extracted_drops_the_vector(world: InferWorld) -> None:
    source = await world.source()
    made = await docs(world, source, a=TOPIC, b=TOPIC)
    model = embedder()
    await world.infer(source, model)
    await world.extract(source, Adapter(version="2", fails="corrupt"))
    await world.infer(source, model)
    assert await world.vectors() == []
    assert await world.candidates(made["a"][0]) == []


# ---- criterion 6: failures -----------------------------------------------------------------


async def test_an_embedder_failure_fails_the_job_and_keeps_evidence(world: InferWorld) -> None:
    source, a, _ = await _two_methods(world)
    model = embedder()
    await world.infer(source, model)
    await world.doc(source, "c", OTHER_TOPIC)
    await world.extract(source)
    before = await world.candidates(a[0])
    model.fail_next("unavailable")
    with pytest.raises(EmbeddingsFailed) as raised:
        await world.infer(source, model)
    assert str(raised.value) == "the embeddings service is unavailable"
    assert await world.candidates(a[0]) == before


async def test_a_disabled_or_unknown_source_is_nothing_to_do(world: InferWorld) -> None:
    off = await world.source(enabled=False)
    await docs(world, off, a=TOPIC)
    model = embedder()
    await world.infer(off, model)
    await world.infer(uuid4(), model)
    assert model.calls == []
    assert await world.inferred() == set()


async def test_at_most_two_connections(world: InferWorld) -> None:
    source, _, _ = await _two_methods(world)
    world.hooked.peak = 0
    await world.infer(source, embedder())
    assert 1 <= world.hooked.peak <= 2


# ---- criterion 7: round trip through related -----------------------------------------------


async def test_a_candidate_is_shown_by_related_only_to_who_may_see_both(
    world: InferWorld,
) -> None:
    source = await world.source()
    made = await docs(world, source, a=TOPIC, b=TOPIC_TOO)
    a, b = made["a"], made["b"]
    model = embedder()
    async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
        await grant(conn, a[0], READERS)
        await grant(conn, b[0], EDITORS)
    await world.infer(source, model)
    async with await psycopg.AsyncConnection.connect(world.url, autocommit=True) as conn:
        seen = {
            who.principals == TOM.principals: await traversal.related(
                conn,
                who,
                scope_for(who, source),
                a[0],
                predicates=None,
                depth=1,
                limit=10,
                freshness=FRESHNESS,
                clock=lambda: datetime.now(UTC) + timedelta(seconds=1),
            )
            for who in (TOM, ALICE)
        }
    # TOM also gets B's own candidate back to A; this is A's.
    (edge,) = [e for e in seen[True].edges if e.subject_asset_id == a[0]]
    (row,) = edge.evidence
    assert edge.object_key == key(b)
    assert edge.object_asset_id == b[0]
    assert (row.method, row.review_status, row.qualifier) == (
        "embedding",
        "candidate",
        model.space.key,
    )
    assert row.score == stored_cosine(TOPIC, TOPIC_TOO)
    assert seen[False].edges == ()
    assert seen[False].root is not None


# ---- criterion 8: canonical keys -----------------------------------------------------------


async def test_keys_are_canonical(world: InferWorld) -> None:
    source, a, b = await _two_methods(world)
    await world.infer(source, embedder())
    rows = await world.candidates(a[0]) + await world.candidates(b[0])
    assert {r[1] for r in rows} == {"co_reference", "embedding"}
    for found in rows:
        assert found[0] == "asset:" + str(UUID(found[0][6:]))


# ---- criterion 9: registration -------------------------------------------------------------


@contextlib.asynccontextmanager
async def _no_connection() -> AsyncIterator[Any]:
    raise AssertionError("building the job handlers opened a database connection")
    yield  # pragma: no cover


@pytest.mark.parametrize(
    "settings",
    [
        Settings(),
        Settings(
            embeddings_endpoint="http://127.0.0.1:9",
            embeddings_model="fake-model",
            embeddings_model_version="1",
            embeddings_dimension=8,
        ),
    ],
    ids=["no-endpoint", "endpoint"],
)
async def test_registration_builds_without_connecting(settings: Settings) -> None:
    env = Env(settings, _no_connection, FakeContentStore(_no_connection), lambda: datetime.now(UTC))
    async with contextlib.AsyncExitStack() as resources:
        handlers = await registry.job_handlers(env, resources)
    (entry,) = [h for h in handlers if h.kind == "infer_relationships"]
    assert entry.after == "link_relationships" == infer_job.JOB_AFTER


def test_the_only_new_importer_of_the_http_embedder_is_the_registry() -> None:
    root = Path(brain.__file__).parent
    importers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ImportFrom) and node.module == "brain.core.http_embedder"
    }
    # The others are M08-1's (the readiness check), M11-5's (the evaluation entry point),
    # M08-9's (the rebuild command) and M10-3's (the read API's query embedder).
    assert importers == {
        "api/search_engines.py",
        "worker/registry.py",
        "core/health.py",
        "evaluation/embedding_main.py",
        "worker/rebuild_index.py",
    }
