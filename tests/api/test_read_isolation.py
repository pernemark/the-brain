"""Nothing that identifies a caller outlives its request (M10-1 criterion 6).

A pool of exactly one connection, so every request of a test reuses one backend (the pid is
asserted equal); the synthetic leak corpus of M03-4, reused unchanged. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import gc
import random
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

from brain.api.run_identity import RunContext
from brain.core.principals import Subject
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.corpus_reads import CorpusReads, corpus_reads, counts_json, new_service, paths
from tests.api.read_support import ASSETS
from tests.api.run_support import UNAUTHORIZED_BODY, UNAVAILABLE_BODY, raw
from tests.permissions.leak.corpus import Corpus
from tests.permissions.leak.harness import AConn, planned

pytestmark = pytest.mark.anyio

ROUNDS = 50


def planned_list(corpus: Corpus, name: str, response: httpx.Response) -> None:
    """``response`` is ``name``'s planned answer for the corpus's main source."""
    assert response.status_code == 200
    assert paths(response) == corpus.expected_paths(name)
    assert response.json()["counts"] == counts_json(corpus.expected_counts(name))


async def test_sequential_callers_on_one_backend(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    x = corpus.ids["a1"]  # alice sees it; bob does not
    canary = planned("a1").canary
    main = str(corpus.source)
    outside = await new_service(corpus_conn, corpus, [corpus.other.source_id])
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        outsider = run.reads.token("service", outside)

        async def answers(token: str) -> tuple[httpx.Response, httpx.Response]:
            got = await run.reads.get(f"/_test/asset/{x}", token, sources=main)
            listed = await run.reads.get(ASSETS, token, sources=main, params={"source": main})
            return got, listed

        alice, bob, service, again = [
            await answers(token)
            for token in (run.token("alice"), run.token("bob"), outsider, run.token("alice"))
        ]
    assert alice[0].status_code == 200
    assert alice[0].json()["asset"]["id"] == str(x)
    planned_list(corpus, "alice", alice[1])
    planned_list(corpus, "bob", bob[1])
    assert bob[0].status_code == 404
    assert service[0].status_code == 404
    assert service[1].json()["assets"] == []
    assert service[1].json()["counts"] == []
    for response in (*bob, *service):
        assert canary.encode() not in response.content
    assert [raw(r) for r in again] == [raw(r) for r in alice]
    pids = {r.json()["pid"] for r in (alice[0], *alice[1:], *bob[1:], *service[1:], *again)}
    assert len(pids) == 1


async def baseline(run: CorpusReads, corpus: Corpus) -> dict[str, Any]:
    plans: dict[str, Any] = {}
    for name in ("alice", "bob", "indexer"):
        response = await run.listed(name, corpus.source, sources=str(corpus.source))
        planned_list(corpus, name, response)
        plans[name] = raw(response)
    return plans


async def test_concurrent_callers_on_one_backend(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    shuffle = random.Random(1001)  # fixed seed: the same orders on every run
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        plans = await baseline(run, corpus)
        for _ in range(ROUNDS):
            names = ["alice", "bob", "indexer"] * 2
            shuffle.shuffle(names)
            got = await asyncio.gather(
                *(run.listed(name, corpus.source, sources=str(corpus.source)) for name in names)
            )
            for name, response in zip(names, got, strict=True):
                assert raw(response) == plans[name], name


async def test_a_refusal_after_a_success_carries_nothing_of_it(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    canary = planned("a1").canary
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        ok = await run.listed("alice", corpus.source)
        assert canary in ok.text
        refused = await run.reads.get(ASSETS, "never-issued", params={"source": str(corpus.source)})
        assert (await run.listed("alice", corpus.source)).status_code == 200
        down = FakeMappingProvider()
        down.fail()
        run.reads.configure(mapping_provider=down)
        unavailable = await run.listed("bob", corpus.source)
    assert refused.status_code == 401
    assert refused.content == UNAUTHORIZED_BODY
    assert unavailable.status_code == 503
    assert unavailable.content == UNAVAILABLE_BODY
    for response in (refused, unavailable):
        assert canary not in response.text
        assert "cache-control" in response.headers


_OPAQUE = (
    types.ModuleType,
    type,
    types.FunctionType,
    types.BuiltinFunctionType,
    types.MethodType,
    types.CodeType,
)


def reachable(roots: list[object], depth: int = 6) -> set[int]:
    """The ids of the objects reachable from ``roots`` within ``depth`` steps, not entering
    modules, classes or functions (so the walk stays on the state it was given)."""
    seen: set[int] = set()
    layer = list(roots)
    for _ in range(depth):
        following: list[object] = []
        for item in layer:
            if id(item) in seen:
                continue
            seen.add(id(item))
            if isinstance(item, _OPAQUE) and item not in roots:
                continue
            following.extend(gc.get_referents(item))
        layer = following
    return seen


async def test_no_caller_is_kept_after_the_requests(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        for name in ("alice", "bob", "indexer", "alice"):
            assert (await run.listed(name, corpus.source)).status_code == 200
        assert (await run.asset("alice", corpus.ids["a1"])).status_code == 200
        app = run.reads.app
        seen = run.reads.seen
        gc.collect()
        api_modules = [m for key, m in sys.modules.items() if key.startswith("brain.api")]
        held = reachable([app, app.state, app.router, *(vars(m) for m in api_modules)])
        assert len(seen) == 5
        for ctx in seen:
            targets = (ctx, ctx.subject, ctx.scope)
            for target in targets:
                assert id(target) not in held, type(target).__name__
                for holder in gc.get_referrers(target):
                    # The test's own record, this loop, or the context that owns it.
                    assert (
                        holder is seen
                        or holder is targets
                        or isinstance(holder, RunContext)
                        or type(holder).__name__ in {"frame", "cell"}
                    ), type(holder).__name__
        assert not [
            value
            for value in vars(app.state).get("_state", {}).values()
            if isinstance(value, (RunContext, Subject))
        ]
