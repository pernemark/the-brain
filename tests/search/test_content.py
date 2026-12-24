"""What is in the documents (M08-3 criteria 4 and 5)."""

from __future__ import annotations

import pytest

from brain.extraction.anchors import LineAnchor, PageAnchor, SectionAnchor, SheetAnchor
from brain.extraction.document import Document, Element
from brain.search import chunks_calc
from brain.testing.fake_embedder import FakeEmbedder, lexical_vector
from tests.search.support import World, bodies, lines


class Texts(FakeEmbedder):
    """Records the texts it was asked to embed."""

    def __init__(self, dimension: int = 16, **limits: int) -> None:
        super().__init__(dimension, **limits)
        self.seen: list[str] = []

    async def embed_batch(
        self, texts: tuple[str, ...], purpose: str
    ) -> tuple[tuple[float, ...], ...]:
        self.seen.extend(texts)
        return await super().embed_batch(texts, purpose)


def _sections() -> Document:
    one, two = SectionAnchor((1,)), SectionAnchor((1, 1))
    return Document(
        "sections",
        (
            Element("heading", one, one, "Orders", level=1),
            Element("text", one, one, "Each order_id is unique."),
            Element("heading", two, two, "Keys", level=2),
            Element("table", two, two, "Columns", rows=(("name", "type"), ("id", "uuid"))),
        ),
    )


def _paged() -> Document:
    return Document(
        "paged",
        (
            Element("text", PageAnchor(1, 1), None, "first page"),
            Element("table", PageAnchor(2, 2), None, "", rows=(("left", "right"),)),
        ),
    )


def _sheets() -> Document:
    anchor = SheetAnchor("Stock", 1, 1, 2, 2)
    return Document(
        "sheets", (Element("sheet", anchor, None, " ", rows=(("item", "qty"), ("bolt", "41"))),)
    )


LINES = lines("one", "two")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("document", "anchors", "starts", "body", "headings"),
    [
        pytest.param(LINES, ["lines=1", "lines=2"], [], "one\n\ntwo", [], id="lines"),
        pytest.param(
            _sections(),
            ["section=1", "section=1", "section=1.1", "section=1.1"],
            [0, 8, 33, 39],
            "Orders\n\nEach order_id is unique.\n\nKeys\n\nColumns\nname\ttype\nid\tuuid",
            ["Orders", "Keys"],
            id="sections",
        ),
        pytest.param(
            _paged(), ["page=1", "page=2"], [], "first page\n\nleft\tright", [], id="paged"
        ),
        pytest.param(_sheets(), ["sheet=Stock!A1:B2"], [0], "item\tqty\nbolt\t41", [], id="sheets"),
    ],
)
async def test_documents_of_each_layout(
    world: World,
    document: Document,
    anchors: list[str],
    starts: list[int],
    body: str,
    headings: list[str],
) -> None:
    source = await world.source()
    asset = await world.add(source, "dir/file.bin", document, title="The title")
    await world.run(source)
    (found,) = await world.of(asset)
    revision = (await world.rows("SELECT current_revision_id FROM assets"))[0][0]
    extraction = (await world.rows("SELECT extraction_id FROM revision_extractions"))[0][0]
    assert list(await world.documents()) == [f"{asset}:0"]
    assert {k: v for k, v in found.items() if not k.startswith("perm_")} == {
        "asset_id": str(asset),
        "revision_id": str(revision),
        "extraction_id": str(extraction),
        "chunk": 0,
        "anchors": anchors,
        "starts": starts,
        "title": "The title",
        "path": "dir/file.bin",
        "headings": headings,
        "body": body,
    }


@pytest.mark.anyio
async def test_identifiers_match_as_written(world: World) -> None:
    source = await world.source()
    await world.add(source, "a.md", lines("call Foo.bar() with order_id"))
    await world.run(source)
    await world.documents()
    for term in ("foo.bar()", "order_id"):
        query = {"query": {"match": {"body.exact": term}}}
        answer = await world.call("POST", f"/{world.alias}/_search", query)
        assert answer.json()["hits"]["total"]["value"] == 1, term


@pytest.mark.anyio
async def test_a_long_element_is_split(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 10)
    source = await world.source()
    asset = await world.add(source, "a.md", lines("abcd efgh ijklmnopqrstuvw"))
    await world.run(source)
    found = await world.of(asset)
    assert bodies(found) == ["abcd efgh ", "ijklmnopqr", "stuvw"]
    assert [d["anchors"] for d in found] == [["lines=1"]] * 3
    assert [d["chunk"] for d in found] == [0, 1, 2]


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["failed", "no_extractor", "no_link", "lost_blob"])
async def test_no_text_gives_one_empty_chunk(world: World, case: str) -> None:
    source = await world.source()
    link = {"no_link": None, "lost_blob": "extracted"}.get(case, case)
    asset = await world.add(source, "folder/report.pdf", link=link)
    if case == "lost_blob":
        rows = await world.rows("SELECT result_hash FROM extractions")
        world.store.overwrite(rows[0][0], b"damaged")
    embedder = Texts()
    await world.run(source, embedder)
    (found,) = await world.of(asset)
    assert (found["body"], found["anchors"], found["headings"]) == ("", [], [])
    assert (found["title"], found["path"]) == ("report.pdf", "folder/report.pdf")
    assert "vector" not in found
    assert embedder.seen == []
    assert (await world.entries())[asset]["reason"] is None


@pytest.mark.anyio
async def test_a_document_over_the_chunk_bound_is_cut(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 3)
    monkeypatch.setattr(chunks_calc, "MAX_CHUNKS", 2)
    source = await world.source()
    asset = await world.add(source, "a.md", lines("aaa", "bbb", "ccc"))
    await world.run(source)
    assert bodies(await world.of(asset)) == ["aaa", "bbb"]
    entry = (await world.entries())[asset]
    assert (entry["chunks"], entry["reason"]) == (2, "too_many_chunks")


@pytest.mark.anyio
async def test_vectors_of_every_non_blank_chunk(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 8)
    source = await world.source()
    blank_table = Element("table", LineAnchor(3, 3), None, "", rows=((" ", "\t"), ("\n", " ")))
    text = lines("red apple", "green pear").elements
    asset = await world.add(source, "a.md", Document("lines", (*text, blank_table)))
    empty = await world.add(source, "b.md", link=None)
    embedder = Texts()
    await world.run(source, embedder)
    found = await world.of(asset) + await world.of(empty)
    filled = [d for d in found if d["body"].strip()]
    blank = [d for d in found if not d["body"].strip()]
    assert filled
    assert len(blank) >= 2
    assert "" in bodies(blank)
    for document in filled:
        expected = lexical_vector(document["body"], 16)
        assert document["vector"] == pytest.approx(expected, abs=1e-6)
        assert (document["space_key"], document["embed_model"], document["embed_version"]) == (
            embedder.space.key,
            "fake-hash",
            "1",
        )
    assert all("vector" not in d and "space_key" not in d for d in blank)
    assert sorted(embedder.seen) == sorted(d["body"] for d in filled)
    wanted = filled[-1]
    knn = {"knn": {"vector": {"vector": wanted["vector"], "k": 3}}}
    answer = await world.call("POST", f"/{world.alias}/_search", {"query": knn})
    assert answer.json()["hits"]["hits"][0]["_source"]["body"] == wanted["body"]


@pytest.mark.anyio
async def test_many_chunks_are_embedded_in_calls_of_the_port_bound(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chunks_calc, "CHUNK_CHARS", 8)
    source = await world.source()
    asset = await world.add(source, "a.md", lines(*[f"w{n:05d}" for n in range(2500)]))
    embedder = Texts(8, max_batch=1024)
    await world.run(source, embedder)
    assert [count for count, _ in embedder.calls] == [1024, 1024, 452]
    found = await world.of(asset)
    assert len(found) == 2500
    assert all("vector" in d for d in found)


@pytest.mark.anyio
async def test_the_embedder_text_bound_narrows_the_chunks(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a.md", lines("aaaa bbbb cccc"))
    await world.run(source, FakeEmbedder(8, max_text_chars=5))
    assert bodies(await world.of(asset)) == ["aaaa ", "bbbb ", "cccc"]
