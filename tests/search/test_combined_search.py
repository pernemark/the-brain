"""The one search over documents and code on real OpenSearch and Zoekt: merging, limit, order,
lines and citations (M08-6 criteria 1 to 5). Synthetic data only.
"""

from __future__ import annotations

import random
from typing import Any
from uuid import uuid4

import httpx
import pytest

from brain.api import envelope
from brain.api.run_identity import RunContext
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import (
    LineAnchor,
    PageAnchor,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
)
from brain.extraction.document import Document, Element
from brain.permissions import revision_facts
from brain.search.code_search import search_code
from brain.search.fusion_calc import fused_assets, item_key
from brain.search.search_errors import IndexRejected
from brain.search.zoekt_client import ZoektClient
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.combined_support import Both, Changed, ids, line_requests, path_of, texts
from tests.search.support import lines

pytestmark = pytest.mark.anyio


async def wiki(both: Both, source: Any, key: str, *content: str, **values: Any) -> Any:
    return await both.world.add(source, key, lines(*content), **values)


async def test_one_result_per_asset_in_the_fused_order(both: Both) -> None:
    pages, repo = await both.world.source(), await both.code.source()
    page = await wiki(both, pages, "page.md", "a needle on a wiki page")
    made = await both.files(
        repo, 1, {"both.py": b"first\nthe needle here\n", "text.txt": b"nothing of it\n"}
    )
    await both.document(made.assets["both.py"], lines("first", "the needle here"))
    await both.document(made.assets["text.txt"], lines("a needle only in the extracted text"))
    await both.index(pages, repo)
    await both.serve(made)

    documents = await q.find(both.world, "needle", pages, repo, limit=50)
    async with both.world.connect() as conn:
        client = ZoektClient(both.code.settings())
        code = await search_code(
            conn,
            q.alice(),
            q.scope(q.alice(), pages, repo),
            "needle",
            limit=50,
            freshness=q.DAY,
            client=client,
        )
        await client.aclose()
    found = await both.search("needle", pages, repo)

    facts = {hit.asset.id: hit.asset for hit in documents.hits}
    facts[code_hit(code, 0)] = code.hits[0].asset

    def key(asset: Any) -> Any:
        return item_key(facts[asset].path, facts[asset].title, asset)

    expected = fused_assets(
        [[(asset, 0) for asset in ranked] for ranked in (q.ids(documents), [code_hit(code, 0)])],
        key,
    )
    assert ids(found) == expected
    assert sorted(ids(found)) == sorted([page, *made.assets.values()])
    twice = next(hit for hit in found.hits if hit.facts.asset.id == made.assets["both.py"])
    assert [(piece.anchor, piece.text) for piece in twice.pieces] == [
        (LineAnchor(2, 2), "the needle here"),
        (LineAnchor(1, 2), "first\n\nthe needle here"),
    ]
    assert not found.more


def code_hit(code: Any, number: int) -> Any:
    return code.hits[number].asset.id


async def corpus(both: Both, documents: int, files: int) -> tuple[Any, Any]:
    pages, repo = await both.world.source(), await both.code.source()
    for number in range(documents):
        await wiki(both, pages, f"p{number:02d}.md", "needle " + "padding " * number)
    names = {f"f{number:02d}.py": b"a needle\n" for number in range(files)}
    made = await both.files(repo, 1, names)
    if files:
        # The last file of the code list is the last document too: found twice, it leads. A
        # document list cut at the limit would not know it.
        await both.document(made.assets[max(names)], lines("needle " + "padding " * 99))
    await both.index(pages, repo)
    await both.serve(made)
    return pages, repo


async def test_a_limit_is_the_start_of_every_larger_one(both: Both) -> None:
    sources = await corpus(both, 7, 8)
    everything = await both.search("needle", *sources)
    assert len(everything.hits) == 15
    assert not everything.more
    assert path_of(everything.hits[0]).endswith("f07.py")
    for limit, more in ((1, True), (5, True), (12, True), (14, True), (15, False), (16, False)):
        found = await both.search("needle", *sources, limit=limit)
        assert found.hits == everything.hits[:limit]
        assert found.more is more


@pytest.mark.parametrize("count", [50, 51])
async def test_more_at_the_largest_limit_counts_documents_beyond_it(both: Both, count: int) -> None:
    pages = await both.world.source()
    for number in range(count):
        await wiki(both, pages, f"p{number:02d}.md", "needle")
    await both.index(pages)
    found = await both.search("needle", pages, limit=50)
    assert len(found.hits) == 50
    assert found.more is (count == 51)


@pytest.mark.parametrize("limit", [0, 51, True, "5"])
async def test_a_bad_limit_is_refused_before_any_request(both: Both, limit: Any) -> None:
    documents, code = q.Tapped(), q.Tapped()
    with pytest.raises(ValueError, match="limit must be"):
        await both.search("needle", uuid4(), limit=limit, documents=documents, code=code)
    assert not documents.exchanges
    assert not code.exchanges


@pytest.mark.parametrize("text", ["", "   ", "a\x00b", "q" * 513, 5])
async def test_a_refused_text_is_empty_before_any_request(both: Both, text: Any) -> None:
    documents, code = q.Tapped(), q.Tapped()
    found = await both.search(text, uuid4(), documents=documents, code=code)
    assert (found.hits, found.more, found.partial, found.fresh_until) == ((), False, False, None)
    assert not documents.exchanges
    assert not code.exchanges


def _shuffled(request: httpx.Request, answer: Any) -> Any:
    files = (answer.get("Result") or {}).get("Files")
    if files:
        random.Random(len(files) + 1).shuffle(files)
        files.reverse()
    return answer


async def test_the_order_is_never_zoekts(both: Both) -> None:
    repo = await both.code.source()
    names = ["needle.py", "a/needle", "xx/needles.md", "needle/a.txt", "b.txt", "a.txt", "c.txt"]
    made = await both.files(repo, 1, dict.fromkeys(names, b"needle\n"))
    await both.serve(made)  # no document index: the order is that of the code candidates alone
    plain = await both.search("needle", repo)
    again = await both.search("needle", repo, code=Changed(_shuffled))
    assert [path_of(hit).removeprefix("acme/widgets/") for hit in plain.hits] == [
        "a/needle",
        "needle.py",
        "xx/needles.md",
        "needle/a.txt",
        "a.txt",
        "b.txt",
        "c.txt",
    ]
    assert plain.hits == again.hits
    first = await both.code.find("needle", repo)
    second = await both.code.find("needle", repo, transport=Changed(_shuffled))
    assert first.hits == second.hits
    assert [hit.asset.id for hit in first.hits] == ids(plain)


async def test_lines_are_asked_for_no_more_than_the_results_need(both: Both) -> None:
    repo = await both.code.source()
    made = await both.files(repo, 1, {f"q{n:02d}.py": b"needle\n" for n in range(60)})
    await both.serve(made)
    tapped = q.Tapped()
    found = await both.search("needle", repo, limit=5, code=tapped)
    assert len(found.hits) == 5
    assert found.more
    assert len(line_requests(tapped)) == 6


async def test_a_file_without_lines_is_left_out_unless_the_documents_found_it(
    both: Both,
) -> None:
    repo = await both.code.source()
    names = {f"q{n:02d}.py": b"needle\n" for n in range(10)}
    made = await both.files(repo, 1, names)
    await both.document(made.assets["q01.py"], lines("needle in the text"))
    await both.index(repo)
    await both.serve(made)

    def gone(request: httpx.Request, answer: Any) -> Any:
        sent = request.content.decode()
        lost = "ChunkMatches" in sent and ("q00" in sent or "q01" in sent)
        return c.answer() if lost else answer

    tapped = Changed(gone)
    found = await both.search("needle", repo, limit=5, code=tapped)
    assert made.assets["q00.py"] not in ids(found)
    assert len(found.hits) == 5
    assert found.more
    kept = next(hit for hit in found.hits if hit.facts.asset.id == made.assets["q01.py"])
    assert texts(kept) == ["needle in the text"]
    # limit + 1 results, and one request more for each candidate that gave none.
    assert len(line_requests(tapped.inner)) <= 6 + 2


def element(kind: str, anchor: Any, text: str = "needle", **values: Any) -> Element:
    return Element(kind, anchor, None, text, **values)


DOCUMENTS = {
    "pages": (
        Document("paged", tuple(element("text", PageAnchor(n, n)) for n in (3, 4, 5))),
        PageAnchor(3, 5),
    ),
    "lines": (
        Document("lines", tuple(element("text", LineAnchor(n, n)) for n in (10, 25, 40))),
        LineAnchor(10, 40),
    ),
    "sections": (
        Document(
            "sections",
            (element("text", SectionAnchor((1,))), element("text", SectionAnchor((2,)))),
        ),
        SectionAnchor((1,)),
    ),
    "slide": (Document("slides", (element("text", SlideAnchor(7, False)),)), SlideAnchor(7, False)),
    "sheet": (
        Document("sheets", (element("sheet", SheetAnchor("Costs", 1, 1, 2, 2), rows=(("x",),)),)),
        SheetAnchor("Costs", 1, 1, 2, 2),
    ),
    "empty": (Document("lines", ()), None),
}


async def test_every_hit_cites_the_catalogs_revision(both: Both) -> None:
    pages, repo = await both.world.source(), await both.code.source()
    made: dict[str, Any] = {}
    for name, (document, _) in DOCUMENTS.items():
        made[name] = await both.world.add(pages, f"needle-{name}", document)
    await both.world.execute(
        "UPDATE assets SET canonical_url = 'https://wiki.example.test/' || path "
        "WHERE source_id = %s",
        pages,
    )
    files = await both.code.repository(repo, 1, {b"needle.bin": b"other words\n"})
    await both.code.index(repo)
    await both.index(pages)
    found = await both.search("needle", pages, repo)
    hits = {hit.facts.asset.id: hit for hit in found.hits}
    assert set(hits) == {*made.values(), *files.values()}

    async with both.world.connect() as conn:
        facts = await revision_facts.current(
            conn, q.alice(), q.scope(q.alice(), pages, repo), list(hits), freshness=q.DAY
        )
    assert {key: hit.facts for key, hit in hits.items()} == facts
    for name, (_, anchor) in DOCUMENTS.items():
        assert hits[made[name]].pieces[0].anchor == anchor, name
    path_only = hits[files[b"needle.bin"]]
    assert [(piece.anchor, piece.text) for piece in path_only.pieces] == [(None, "")]
    for hit in found.hits:
        for piece in hit.pieces:
            assert piece.anchor is None or anchor_text(piece.anchor)

    items = [
        envelope.CitedItem(
            hit.facts.asset,
            hit.facts.revision_id,
            hit.facts.source_revision,
            hit.facts.captured_at,
            hit.facts.revision_link,
            hit.pieces[0].anchor,
            hit.pieces[0].text,
            hit.facts.newer_at_source,
            False,
        )
        for hit in found.hits
    ]
    context = RunContext(q.alice(), q.scope(q.alice(), pages, repo), ())
    assert len(envelope.build(context, items).results) == len(found.hits)


async def test_an_anchor_that_does_not_parse_is_a_fixed_error(both: Both) -> None:
    pages = await both.world.source()
    await wiki(both, pages, "a.md", "needle")
    await both.index(pages)

    def broken(request: httpx.Request, answer: Any) -> Any:
        for doc in answer.get("docs", []):
            doc["_source"]["anchors"] = ["lines=1", "canary-anchor"]
        return answer

    with pytest.raises(IndexRejected) as caught:
        await both.search("needle", pages, documents=Changed(broken))
    assert "canary" not in str(caught.value)
    assert caught.value.__context__ is None
