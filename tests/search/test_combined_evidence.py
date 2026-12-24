"""The one search: what changed meanwhile, what is hidden, partial sources, failures and freshness
(M08-6 criteria 6 to 9, 12, 13). Synthetic data only.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import fields
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.permissions import revision_facts
from brain.search import code_search, combined_search
from brain.search.combined_results import Piece, SearchHit, SearchResults
from brain.search.search_errors import IndexUnavailable
from brain.testing.fake_embedder import FakeEmbedder
from tests.search import query_support as q
from tests.search.code_bulk import Shard, change, delete, respool
from tests.search.combined_support import Both, ids, line_requests, path_of, texts
from tests.search.support import ALICE, BOB, lines

pytestmark = pytest.mark.anyio

NAMES = ["q0.py", "q1.py", "q2.py", "q3.py"]


async def four(both: Both, *, documents: bool = False) -> tuple[UUID, Shard]:
    repo = await both.code.source()
    made = await both.files(repo, 1, dict.fromkeys(NAMES, b"needle\n"), documents=documents)
    await both.index(repo)
    await both.serve(made)
    return repo, made


def before_the_facts(monkeypatch: pytest.MonkeyPatch, act: Callable[[], Awaitable[None]]) -> None:
    read = revision_facts.current

    async def changed(*args: Any, **kwargs: Any) -> Any:
        await act()
        return await read(*args, **kwargs)

    monkeypatch.setattr(revision_facts, "current", changed)


async def revise(both: Both, asset: UUID) -> None:
    await change(both.code, [asset], b"rewritten\n")


async def remove(both: Both, asset: UUID) -> None:
    await delete(both.code, [asset])


async def revoke(both: Both, asset: UUID) -> None:
    await both.code.grant(asset, (BOB,), age=timedelta())


@pytest.mark.parametrize("act", [revise, remove, revoke])
async def test_what_changed_after_verification_is_not_returned(
    both: Both, monkeypatch: pytest.MonkeyPatch, act: Callable[[Both, UUID], Awaitable[None]]
) -> None:
    repo, made = await four(both, documents=True)
    target = made.assets["q0.py"]
    before_the_facts(monkeypatch, lambda: act(both, target))
    tapped = q.Tapped()
    found = await both.search("needle", repo, limit=3, code=tapped)
    assert sorted(ids(found)) == sorted(made.assets[name] for name in NAMES[1:])
    assert not found.more  # four candidates, and no fourth result
    assert not any("q0" in asked for asked in line_requests(tapped))


async def test_facts_read_in_pieces_give_the_same_answer(
    both: Both, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More verified assets than one read of the facts takes (M08-14, amendment)."""
    repo, _ = await four(both, documents=True)
    limits = (1, 3, 4, 50)
    whole = [await both.search("needle", repo, limit=limit) for limit in limits]
    assert [found.more for found in whole] == [True, True, False, False]
    monkeypatch.setattr(revision_facts, "MAX_ASSETS", 3)
    for limit, expected in zip(limits, whole, strict=True):
        found = await both.search("needle", repo, limit=limit)
        assert (found.hits, found.more) == (expected.hits, expected.more)


async def test_what_changed_in_a_later_piece_of_the_facts_is_not_returned(
    both: Both, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = await four(both, documents=True)
    target = ids(await both.search("needle", repo))[-1]  # in the second piece of two
    read, asked = revision_facts.current, []

    async def changed(*args: Any, **kwargs: Any) -> Any:
        asked.append(list(args[3]))
        if len(asked) == 1:
            await revise(both, target)
        return await read(*args, **kwargs)

    monkeypatch.setattr(revision_facts, "current", changed)
    monkeypatch.setattr(revision_facts, "MAX_ASSETS", 2)
    found = await both.search("needle", repo)
    assert [len(piece) for piece in asked] == [2, 2]
    assert target in asked[1]
    assert target not in ids(found)
    assert len(found.hits) == 3


async def test_two_revisions_of_one_asset_drop_it(
    both: Both, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The documents verified one revision, the code search the next: neither is shown."""
    repo, made = await four(both, documents=True)
    target = made.assets["q0.py"]
    candidates = code_search.code_candidates

    async def reindexed(*args: Any, **kwargs: Any) -> Any:
        await change(both.code, [target], b"a newer needle\n")
        held = dict.fromkeys(NAMES, b"needle\n") | {"q0.py": b"a newer needle\n"}
        snapshot = await respool(both.code, repo, 1, held)
        await both.code.until(repo, {"r1": snapshot})
        found = await candidates(*args, **kwargs)
        assert target in [one.asset.id for one in found.ranked]
        return found

    monkeypatch.setattr(combined_search, "code_candidates", reindexed)
    documents = await q.find(both.world, "needle", repo)
    assert target in q.ids(documents)
    tapped = q.Tapped()
    found = await both.search("needle", repo, code=tapped)
    assert sorted(ids(found)) == sorted(made.assets[name] for name in NAMES[1:])
    assert not any("q0" in asked for asked in line_requests(tapped))


async def test_nothing_hidden_counts(both: Both) -> None:
    """With vectors, so that the documents are fused from two lists before they are fused with
    the code."""
    pages, repo = await both.world.source(), await both.code.source()
    embedder = FakeEmbedder(8)
    for number in range(3):
        await both.world.add(pages, f"p{number}.md", lines("one needle " + "word " * number))
    mine = await both.files(repo, 1, dict.fromkeys(NAMES, b"needle\n"), documents=True)
    await both.index(pages, repo, embedder=embedder)
    await both.serve(mine)
    alone = [
        await both.search("needle", pages, repo, limit=limit, embedder=embedder)
        for limit in (2, 7, 50)
    ]

    for number in range(60):
        await both.world.add(
            pages, f"needle-{number}.md", lines("needle " * 9), title="needle", principals=(BOB,)
        )
    theirs = await both.files(
        repo, 2, {f"needle{n}": b"needle\n" * 9 for n in range(20)}, shown=set(), documents=True
    )
    # Indexed as alice's and revoked since: the index still offers them to her.
    revoked = [
        await both.world.add(pages, f"old-needle-{number}.md", lines("needle"), title="needle")
        for number in range(5)
    ]
    await both.index(pages, repo, embedder=embedder)
    await both.serve(mine, theirs)
    for asset in revoked:
        await both.world.grant(asset, (BOB,), age=timedelta())
    assert [
        await both.search("needle", pages, repo, limit=limit, embedder=embedder)
        for limit in (2, 7, 50)
    ] == alone
    assert len(alone[2].hits) == 7
    assert not alone[2].more


async def note(both: Both, source: UUID, partial: bool) -> None:
    await both.world.execute(
        "INSERT INTO coverage_sources (source_id, partial, finished_at) VALUES (%s, %s, now()) "
        "ON CONFLICT (source_id) DO UPDATE SET partial = excluded.partial",
        source,
        partial,
    )


async def test_partial_is_about_the_searched_sources(both: Both) -> None:
    one, two, outside = [await both.world.source() for _ in range(3)]
    await note(both, one, False)
    await note(both, outside, True)

    async def partial() -> bool:
        return (await both.search("needle", one, two)).partial

    assert await partial()  # ``two`` finished no pass
    await note(both, two, False)
    assert not await partial()
    await note(both, two, True)
    assert await partial()


async def test_without_zoekt_the_documents_are_found(both: Both) -> None:
    repo, made = await four(both, documents=True)
    await note(both, repo, False)
    found = await both.search("needle", repo, zoekt_url=None)
    assert sorted(ids(found)) == sorted(made.assets.values())
    assert all([text.strip() for text in texts(hit)] == ["needle"] for hit in found.hits)
    assert not found.partial
    assert found.fresh_until is not None


def refused(_: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("canary-engine")


def broken() -> list[dict[str, Any]]:
    """The arguments that break one engine each."""
    return [{"documents": q.Tapped(refused)}, {"code": q.Tapped(refused)}]


async def test_each_engine_failing_fails_the_search(both: Both) -> None:
    """The document index does. Without the code index the documents come, and the answer says
    that it may miss something (M08-23)."""
    repo, made = await four(both, documents=True)
    await note(both, repo, False)
    documents, code = broken()
    with pytest.raises(IndexUnavailable) as caught:
        await both.search("needle", repo, **documents)
    assert str(caught.value) == IndexUnavailable.text
    assert caught.value.__context__ is None
    found = await both.search("needle", repo, **code)
    assert sorted(ids(found)) == sorted(made.assets.values())
    assert all([text.strip() for text in texts(hit)] == ["needle"] for hit in found.hits)
    assert (found.partial, found.more) == (True, False)


@pytest.mark.parametrize("old", ["documents", *NAMES])
async def test_fresh_until_is_the_earliest_of_all_of_them(
    both: Both, monkeypatch: pytest.MonkeyPatch, old: str
) -> None:
    """Candidates are verified two at a time, so the oldest evidence is in the first piece or
    the second. The document of the wiki page is the other search."""
    monkeypatch.setattr(code_search, "PIECE", 2)
    pages, repo = await both.world.source(), await both.code.source()
    made = await both.files(repo, 1, dict.fromkeys(NAMES, b"needle\n"))
    page = await both.world.add(pages, "p.md", lines("needle"))
    await both.index(pages)
    await both.serve(made)
    target = page if old == "documents" else made.assets[old]
    # Newer evidence for all the others: the target's is the oldest.
    for asset in (page, *made.assets.values()):
        if asset != target:
            await both.world.grant(asset, (ALICE,), age=timedelta())
    read_at = await both.world.rows(
        "SELECT min(e.read_at) FROM assets a JOIN permission_evidence e "
        "ON e.id = a.current_evidence_id"
    )
    earliest = read_at[0][0] + q.DAY.window("fake")
    found = await both.search("needle", pages, repo)
    assert found.fresh_until == earliest
    code_only = await both.code.find("needle", repo)
    assert (code_only.fresh_until == earliest) is (old != "documents")


async def test_nothing_of_the_content_is_logged_or_shown_by_repr(
    both: Both, caplog: pytest.LogCaptureFixture
) -> None:
    pages, repo = await both.world.source(), await both.code.source()
    await both.world.add(
        pages,
        "canary-path.md",
        lines("canary-text"),
        title="canary-title",
        principals=("github:user/canary-principal",),
    )
    made = await both.files(repo, 1, {"canary-file.py": b"canary-text\n"})
    await both.world.grant(
        made.assets["canary-file.py"], ("github:user/canary-principal",), age=timedelta()
    )
    await both.index(pages, repo)
    await both.serve(made)
    who = q.person("github:user/canary-principal")
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    found = await both.search("canary-text", pages, repo, who=who)
    assert len(found.hits) == 2
    assert any(path_of(hit).endswith("canary-file.py") for hit in found.hits)
    shown = [repr(found), *map(repr, found.hits)]
    shown += [repr(piece) for hit in found.hits for piece in hit.pieces]
    documents, code = broken()
    with pytest.raises(IndexUnavailable) as caught:
        await both.search("canary-text", pages, repo, who=who, **documents)
    shown += [str(caught.value), repr(caught.value)]
    without = await both.search("canary-text", pages, repo, who=who, **code)
    assert len(without.hits) == 2  # the document index finds the file by its path
    shown += [repr(without), *map(repr, without.hits)]
    ours = [r.getMessage() + str(r.__dict__) for r in caplog.records if r.name.startswith("brain")]
    assert "canary" not in " ".join(shown + ours)
    assert [field.name for field in fields(SearchResults)] == [
        "hits",
        "more",
        "partial",
        "fresh_until",
    ]
    assert [field.name for field in fields(SearchHit)] == ["facts", "pieces"]
    assert [field.name for field in fields(Piece)] == ["anchor", "text"]
