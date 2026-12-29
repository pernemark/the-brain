"""The passage of every chunk stands in the extracted text at the anchor that cites it (M10-20
criterion 3), over generated files and the real extractors, without a store. Pure: what ``search``
cites is made by its own functions, and ``read`` with ``form=extracted`` gives ``excerpt_at``.
Every word is invented."""

from __future__ import annotations

import random
from collections.abc import Callable

import pytest

from brain.extraction import Document, excerpt_at, parse_anchor
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.extractor import ExtractionRequest, Extractor
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.text_extractors import CodeExtractor, TextExtractor
from brain.search import combined_search
from brain.search.chunks_calc import chunk_document
from brain.search.place_calc import places

pytestmark = pytest.mark.anyio

WORDS = ("quince", "medlar", "damson", "sloe", "mulberry", "a&b", "<x>", "*", "`", "é", "-")


def words(rng: random.Random, escaped: bool = False) -> str:
    said = " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 30)))
    return said.replace("&", "&amp;").replace("<", "&lt;") if escaped else said


def markdown(rng: random.Random) -> str:
    def block() -> str:
        return rng.choice(
            [
                f"## {words(rng)}",
                words(rng),
                f"{words(rng)}\n{words(rng)}",
                f"```\n{words(rng)}\n\n{words(rng)}\n```",
                f"- {words(rng)}\n- {words(rng)}",
                f"| a | b |\n|---|---|\n| {words(rng)} | 2 |",
            ]
        )

    return "".join(block() + "\n" * rng.randint(2, 5) for _ in range(rng.randint(3, 40)))


def html(rng: random.Random) -> str:
    def block() -> str:
        one, two = words(rng, True), words(rng, True)
        return rng.choice(
            [
                f"<h2>{one}</h2>",
                f"<p>{one} <b>{two}</b> &amp;\n{words(rng, True)}</p>",
                f"<ul>\n<li>{one}</li>\n<li>{two}</li>\n</ul>",
                f"<pre>{one}\n\n{two}</pre>",
                f"<table><tr><td>{one}</td><td>{two}</td></tr></table>",
                f"<!-- {one} -->",
            ]
        )

    body = "".join(block() + "\n" * rng.randint(0, 2) for _ in range(rng.randint(3, 40)))
    return f"<html><head><title>t</title></head><body>\n{body}</body></html>\n"


def plain(rng: random.Random) -> str:
    return "".join(words(rng) + "\n" * rng.randint(1, 3) for _ in range(rng.randint(3, 60)))


KINDS: dict[str, tuple[Extractor, Callable[[random.Random], str]]] = {
    "text/markdown": (MarkdownExtractor(), markdown),
    "text/html": (HtmlExtractor(), html),
    "text/plain": (TextExtractor(), plain),
    "text/x-python": (CodeExtractor(), plain),
}


async def extracted(adapter: Extractor, media_type: str, source: str) -> Document:
    made = await adapter.extract(ExtractionRequest(source.encode(), media_type))
    assert isinstance(made, Document)
    return made


def cited(document: Document, limit: int) -> list[tuple[str | None, str]]:
    """``(anchor, text)`` of every passage that ``search`` can cut from the chunks."""
    chunks, cut = chunk_document(document, limit=limit, max_chunks=10_000)
    assert not cut
    found: list[tuple[str | None, str]] = []
    for chunk in chunks:
        if chunk.starts:
            found += list(places(chunk.anchors, chunk.body, list(chunk.starts)))
        elif chunk.anchors:
            anchor = combined_search._anchor(chunk.anchors)
            assert anchor is not None
            found.append((anchor_text(anchor), chunk.body))
    return found


@pytest.mark.parametrize("media_type", KINDS)
async def test_every_chunk_is_read_back_where_it_is_cited(media_type: str) -> None:
    adapter, made = KINDS[media_type]
    rng = random.Random(media_type)
    seen = 0
    for _ in range(150):
        document = await extracted(adapter, media_type, made(rng))
        for anchor, passage in cited(document, rng.choice((40, 200, 1000))):
            assert anchor is not None
            read = excerpt_at(document, parse_anchor(anchor), limit=1_000_000)
            assert read is not None
            assert passage in read.text
            seen += 1
    assert seen > 500
