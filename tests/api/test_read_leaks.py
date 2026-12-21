"""Hidden is indistinguishable from missing, and unknown evidence is no access, through the run
path (M10-1 criteria 8 and 9). The synthetic leak corpus of M03-4, reused unchanged; real
PostgreSQL; a pool of one connection. Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.api.corpus_reads import NEVER, CorpusReads, corpus_reads, counts_json, grant, paths
from tests.api.read_support import ASSET, NOT_FOUND_BODY
from tests.api.run_support import UNAUTHORIZED_BODY, raw
from tests.permissions.leak.corpus import SUBJECTS, Corpus
from tests.permissions.leak.harness import AConn

pytestmark = pytest.mark.anyio


async def disable(conn: AConn, source: object) -> None:
    await conn.execute("UPDATE sources SET enabled = false WHERE id = %s", (source,))


async def test_every_hidden_asset_answers_like_a_missing_one(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    ids, other = corpus.ids, corpus.other_asset
    main, both = str(corpus.source), f"{corpus.source},{corpus.other.source_id}"
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        # Controls: each of these is visible to alice before it is hidden.
        assert (await run.asset("alice", ids["a1"], sources=main)).status_code == 200
        assert (await run.asset("alice", other, sources=both)).status_code == 200
        await grant(corpus_conn, corpus, ids["a1"], "editors")  # revoked after a visible read
        hidden = [
            await run.asset("alice", ids["a2"], sources=main),  # no grant for alice
            await run.asset("alice", ids["u1"], sources=main),  # unknown evidence
            await run.asset("alice", ids["e1"], sources=main),  # error evidence
            await run.asset("alice", ids["x2"], sources=main),  # no evidence
            await run.asset("alice", ids["st1"], sources=main),  # stale by one second
            await run.asset("alice", ids["a1"], sources=main),  # revoked after a visible read
            await run.asset("alice", ids["r1"], sources=main),  # revoked by the source
            await run.asset("alice", ids["d1"], sources=main),  # deleted
            await run.asset("alice", ids["t1"], sources=main),  # tombstone
            await run.asset("alice", other, sources=main),  # outside the scope
            await run.asset("alice", NEVER, sources=main),  # never existed
            await run.asset("alice", "not-a-uuid", sources=main),  # does not parse
            await run.asset("alice", str(NEVER).upper(), sources=main),
        ]
        await disable(corpus_conn, corpus.other.source_id)
        hidden.append(await run.asset("alice", other, sources=both))  # in a disabled source
        unauthenticated = [
            await run.reads.get(ASSET.format(ids["a3"])),
            await run.reads.get(ASSET.format(NEVER)),
        ]
    assert hidden[0].status_code == 404
    assert hidden[0].content == NOT_FOUND_BODY
    for response in hidden[1:]:
        assert raw(response) == raw(hidden[0])
    assert unauthenticated[0].content == UNAUTHORIZED_BODY
    assert raw(unauthenticated[0]) == raw(unauthenticated[1])


async def test_hidden_and_missing_sources_list_identically(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    other, main = corpus.other.source_id, str(corpus.source)
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        assert paths(await run.listed("alice", other)) != []  # control: the public asset
        outside = await run.listed("alice", other, sources=main)
        await disable(corpus_conn, other)
        disabled = await run.listed("alice", other)
        never = await run.listed("alice", NEVER)
    assert outside.status_code == 200
    assert outside.json()["assets"] == []
    assert raw(outside) == raw(disabled) == raw(never)


async def test_no_invisible_canary_reaches_any_subject(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        for name in SUBJECTS:
            await check_subject(run, corpus, name)


async def check_subject(run: CorpusReads, corpus: Corpus, name: str) -> None:
    # The corpus's own scope: the main source (its other source is outside every scope).
    main = str(corpus.source)
    hidden = corpus.invisible_canaries(name)
    answers = [
        await run.listed(name, corpus.source, sources=main),
        await run.listed(name, corpus.other.source_id, sources=main),
        await run.listed(name, NEVER, sources=main),
    ]
    targets = [*corpus.ids.values(), corpus.other_asset, NEVER]
    answers += [await run.asset(name, asset_id, sources=main) for asset_id in targets]
    for response in answers:
        text = response.content.decode() + repr(response.headers)
        assert not [mark for mark in hidden if mark in text], name
    # The control: what the subject may see is all there.
    assert paths(answers[0]) == corpus.expected_paths(name)
    assert answers[0].json()["counts"] == counts_json(corpus.expected_counts(name))
    visible = {planned.key for planned in corpus.visible(name)}
    for key, asset_id in corpus.ids.items():
        expected = 200 if key in visible else 404
        assert (await run.asset(name, asset_id, sources=main)).status_code == expected, (name, key)


async def test_unknown_error_and_stale_evidence_is_no_access(
    corpus_url: str, corpus_conn: AConn, corpus: Corpus, tmp_path: Path
) -> None:
    unreadable = ("u1", "e1", "st1")  # their source grants readers, which alice holds
    async with corpus_reads(corpus_url, corpus_conn, corpus, tmp_path) as run:
        for name in SUBJECTS:
            listed = paths(await run.listed(name, corpus.source))
            for key in unreadable:
                assert not [path for path in listed if f"/{key}-" in path]
                response = await run.asset(name, corpus.ids[key])
                assert response.content == NOT_FOUND_BODY
        # The control: the same assets with fresh known evidence granting alice's group.
        for key in unreadable:
            await grant(corpus_conn, corpus, corpus.ids[key], "readers")
        listed = paths(await run.listed("alice", corpus.source))
        for key in unreadable:
            assert [path for path in listed if f"/{key}-" in path]
            assert (await run.asset("alice", corpus.ids[key])).status_code == 200
            assert (await run.asset("bob", corpus.ids[key])).status_code == 404
