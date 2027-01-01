"""The XHTML reader (M07-4 criteria 5, 6, 7 and 9), on recorded and hand-written answers."""

from __future__ import annotations

import asyncio
import builtins
import subprocess
import sys
import time
from pathlib import Path

import pytest

from brain.extraction import tika_blocks_calc, tika_table_calc, tika_xhtml
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.document import Document
from brain.extraction.document_codec import encode
from brain.extraction.extractor import ExtractionRequest, Extractors
from brain.extraction.extractor_guard import run
from brain.extraction.result import ExtractionFailure, ExtractionResult
from tests.extraction.adapter_support import SliceClock
from tests.extraction.tika_inputs import DOCX, PDF, PPTX, inputs
from tests.extraction.tika_support import RECORDED, FakeTika, read_xhtml, recorded, xhtml

pytestmark = pytest.mark.anyio

PPT = "application/vnd.ms-powerpoint"

ROOT = Path(__file__).resolve().parents[2]


def seen(document: Document) -> list[tuple[str, str, object]]:
    return [(e.kind, anchor_text(e.anchor), e.rows or e.text) for e in document.elements]


def lost(document: Document) -> list[tuple[str, str]]:
    return [(anchor_text(f.anchor), f.reason) for f in document.part_failures]


async def read(body: str, head: str = "", essence: str = DOCX) -> Document:
    return await read_xhtml(xhtml(body, head), essence)


# --- refused XML --------------------------------------------------------------------------------

HOSTILE = {
    "dtd": b'<!DOCTYPE html SYSTEM "file:///nonexistent.dtd"><html><body/></html>',
    "internal entity": (
        b'<!DOCTYPE html [<!ENTITY a "canary">]><html><body><p>&a;</p></body></html>'
    ),
    "external entity": (
        b'<!DOCTYPE html [<!ENTITY a SYSTEM "file:///etc/hostname">]>'
        b"<html><body><p>&a;</p></body></html>"
    ),
    "not xml": b"<html><body><p>open</body></html>",
    "not utf-8": b"<html><body>\xff</body></html>",
}


@pytest.mark.parametrize("name", list(HOSTILE))
async def test_hostile_xml_is_an_extractor_error_and_opens_nothing(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[object] = []
    tika = FakeTika()
    tika.body = HOSTILE[name]
    selected = Extractors((tika.adapter(),)).candidates(PDF)[0]
    real = builtins.open

    def counting(file: object, *args: object, **kwargs: object) -> object:
        if "nonexistent" in str(file) or "hostname" in str(file):
            opened.append(file)
        return real(file, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(builtins, "open", counting)
    result = await run(selected, ExtractionRequest(b"x", PDF), max_bytes=9, timeout=5.0)
    assert result.outcome == ExtractionFailure("extractor_error")
    assert opened == []


async def test_the_head_never_reaches_the_document() -> None:
    head = '<title>head-canary</title><meta name="dc:creator" content="meta-canary"/>'
    document = await read("<p>Body.</p>", head)
    result = ExtractionResult("0" * 64, PDF, "tika", "1", document)
    assert b"canary" not in encode(result)
    assert seen(document) == [("text", "section=0", "Body.")]


async def test_script_style_and_object_are_dropped() -> None:
    document = await read("<p>a<script>x()</script><style>p{}</style><object>o</object>b</p>")
    assert seen(document) == [("text", "section=0", "ab")]


# --- layouts and anchors ------------------------------------------------------------------------


async def test_three_pages_and_text_between_them() -> None:
    document = await read(
        "<p>before canary</p>"
        '<div class="page"><p>one</p></div>'
        "<p>between canary</p><p>more canary</p>"
        '<div class="page"><p>two</p></div>'
        '<div class="page"><div class="annotation">three</div></div>'
        "<ul><li>after canary</li></ul>",
        essence=PDF,
    )
    assert document.layout == "paged"
    assert seen(document) == [
        ("text", "page=1", "one"),
        ("text", "page=2", "two"),
        ("text", "page=3", "three"),
    ]
    assert lost(document) == [
        ("page=1", "unsupported"),  # before the first page
        ("page=1", "unsupported"),  # between the first and the second
        ("page=3", "unsupported"),
    ]


async def test_a_run_outside_pages_is_one_failure_per_place() -> None:
    document = await read(
        '<div class="page"><p>one</p></div><p>x</p><div class="page"/><p>y</p>', essence=PDF
    )
    assert lost(document) == [
        ("page=1", "unsupported"),
        ("page=2", "unsupported"),
        ("page=2", "no_text"),  # read by OCR: what stands after it does not hide that (M07-6)
    ]


async def test_a_deck_with_marked_notes() -> None:
    slide = (
        '<div class="slide"><div class="slide-master-content"/>'
        '<div class="slide-content"><p>T{n}</p></div>'
        '<div class="notes"><div class="notes-content"><p>N{n}</p></div></div></div>'
    )
    deck = "".join(slide.format(n=n) for n in (1, 2, 3))
    document = await read(f'<div class="slideShow">{deck}</div>', essence=PPTX)
    assert document.layout == "slides"
    assert seen(document) == [
        item
        for n in (1, 2, 3)
        for item in (("text", f"slide={n}", f"T{n}"), ("notes", f"slide={n}/notes", f"N{n}"))
    ]
    assert lost(document) == []


async def test_notes_after_a_slide_and_a_table_in_notes() -> None:
    document = await read(
        '<div class="slide-content"><p>T</p></div>'
        '<div class="slide-notes"><h1>H</h1><table><tr><td>a</td><td>b</td></tr></table></div>',
        essence=PPTX,
    )
    assert seen(document) == [
        ("text", "slide=1", "T"),
        ("notes", "slide=1/notes", "H"),
        ("notes", "slide=1/notes", "a\tb"),
    ]


async def test_sections_with_a_preamble() -> None:
    document = await read(
        "<p>pre</p><h1>One</h1><p>a</p><h2>Sub</h2><ul><li>b</li></ul><h1>Two</h1>"
        "<dl><dt>term</dt><dd>meaning</dd></dl>loose"
    )
    assert [
        (e.kind, anchor_text(e.anchor), e.section and anchor_text(e.section), e.level, e.text)
        for e in document.elements
    ] == [
        ("text", "section=0", None, None, "pre"),
        ("heading", "section=1", "section=1", 1, "One"),
        ("text", "section=1", "section=1", None, "a"),
        ("heading", "section=1.1", "section=1.1", 2, "Sub"),
        ("text", "section=1.1", "section=1.1", None, "b"),
        ("heading", "section=2", "section=2", 1, "Two"),
        ("text", "section=2", "section=2", None, "term"),
        ("text", "section=2", "section=2", None, "meaning"),
        ("text", "section=2", "section=2", None, "loose"),
    ]


async def test_tables_keep_rows_and_nested_ones_join_their_cell() -> None:
    document = await read(
        "<table><tr>\t<th><p>Name</p></th>\t<td>Count</td></tr>"
        "<tr><td><table><tr><td>in</td><td>ner</td></tr></table></td><td>  7 </td></tr></table>"
        "<table><tr><td> </td></tr></table><p>  \n </p><p/><div>  </div>"
    )
    assert seen(document) == [("table", "section=0", (("Name", "Count"), ("in\nner", "7")))]


async def test_block_text_is_kept_as_tika_gives_it_between_its_ends() -> None:
    document = await read("<p>\n  two   spaces\nand <b>bold</b>  </p>")
    assert seen(document) == [("text", "section=0", "two   spaces\nand bold")]


async def test_deep_nesting_is_a_document() -> None:
    document = await read("<div>" * 10_000 + "deep" + "</div>" * 10_000 + "<p>after</p>")
    assert seen(document) == [("text", "section=0", "deep"), ("text", "section=0", "after")]


# --- embedded documents -------------------------------------------------------------------------

PAGE = '<div class="page"><p>{}</p></div>'
SLIDE = '<div class="slide-content"><p>{}</p></div>'


@pytest.mark.parametrize("essence", ["message/rfc822", DOCX, "application/rtf"])
async def test_only_a_pdf_or_a_presentation_has_pages_or_slides(essence: str) -> None:
    body = "<p>body</p>" + PAGE.format("attached page") + SLIDE.format("attached slide")
    document = await read(body, essence=essence)
    assert document.layout == "sections"
    assert [e.text for e in document.elements] == ["body", "attached page", "attached slide"]
    assert lost(document) == []


async def test_a_pdfs_own_pages_only() -> None:
    body = (
        '<div class="page"><p>one</p>' + PAGE.format("annotated") + "</div>"
        '<div source="attachment" class="embedded" id="in.pdf"/>' + PAGE.format("attached")
    )
    document = await read(body, essence=PDF)
    assert seen(document) == [("text", "page=1", "one"), ("text", "page=1", "annotated")]
    assert lost(document) == [("page=1", "unsupported")]


async def test_a_decks_own_slides_only() -> None:
    body = (
        SLIDE.format("one")
        + '<div class="package-entry"><h1>in.pptx</h1>'
        + SLIDE.format("attached")
        + "</div>"
        + SLIDE.format("two")
    )
    document = await read(body, essence=PPTX)
    assert seen(document) == [("text", "slide=1", "one"), ("text", "slide=2", "two")]
    assert lost(document) == [("slide=1", "unsupported")]


# --- bounds -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "value"), [("MAX_ELEMENTS", 2), ("MAX_DOCUMENT_CHARS", 2)])
async def test_the_rest_is_one_failure_at_the_first_block_not_extracted(
    name: str, value: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tika_blocks_calc, name, value)
    document = await read("<h1>a</h1><p>b</p><h1>c</h1><p>d</p><h1>e</h1>")
    assert [e.text for e in document.elements] == ["a", "b"]
    assert lost(document) == [("section=2", "too_large")]


async def test_too_many_part_failures_end_the_document(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tika_xhtml, "MAX_PART_FAILURES", 2)
    page = '<div class="page"><p>x</p></div><p>out</p>'
    document = await read(page * 3, essence=PDF)
    assert lost(document) == [("page=1", "unsupported"), ("page=2", "too_large")]


async def test_a_block_over_the_element_bound_is_a_part_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tika_table_calc, "MAX_ELEMENT_CHARS", 5)
    document = await read(
        "<p>short</p><p>much too long</p><table><tr><td>much too long</td></tr></table><p>z</p>"
    )
    assert [e.text for e in document.elements] == ["short", "z"]
    assert lost(document) == [("section=0", "too_large")] * 2


async def test_a_page_past_the_limit_starts_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tika_xhtml, "MAX_PAGE", 2)
    document = await read('<div class="page"><p>x</p></div>' * 4, essence=PDF)
    assert [anchor_text(e.anchor) for e in document.elements] == ["page=1", "page=2"]
    assert lost(document) == [("page=2", "too_large")]


# --- criteria 6 and 7 ---------------------------------------------------------------------------


class Reading:
    name, version, family = "reading", "1", "fake"
    media_types = frozenset({PDF})

    def __init__(self, body: bytes) -> None:
        self.body = body

    async def extract(self, request: ExtractionRequest) -> Document:
        return await read_xhtml(self.body, PDF)


LARGE = xhtml(("<p>" + "word " * 200 + "</p>") * 9_000)


async def test_the_loop_is_not_blocked() -> None:
    assert len(LARGE) > 8 * 1024 * 1024
    turns = 0

    async def tick() -> None:
        nonlocal turns
        while True:
            await asyncio.sleep(0)
            turns += 1

    ticker = asyncio.create_task(tick())
    await read_xhtml(LARGE, PDF)
    ticker.cancel()
    assert turns >= 100


async def test_the_guard_times_the_reader_out(monkeypatch: pytest.MonkeyPatch) -> None:
    selected = Extractors((Reading(LARGE),)).candidates(PDF)[0]
    clock = SliceClock(monkeypatch)
    await read_xhtml(LARGE, PDF)
    whole = clock.slices
    assert whole >= 100
    result = await run(selected, ExtractionRequest(b"x", PDF), max_bytes=9, timeout=5)
    assert result.outcome == ExtractionFailure("timeout")
    assert clock.slices - whole <= 8


SHAPES = {
    "short paragraphs": lambda size: "<p>a</p>" * (size // 8),
    "one paragraph": lambda size: "<p>" + "a " * (size // 2) + "</p>",
    "deep nesting": lambda size: "<div>" * (size // 11) + "a" + "</div>" * (size // 11),
}


@pytest.mark.parametrize("shape", list(SHAPES))
async def test_the_time_is_linear(shape: str) -> None:
    async def cost(size: int) -> float:
        body = xhtml(SHAPES[shape](size))
        times = []
        for _ in range(3):
            started = time.thread_time()  # CPU time: waiting for a core does not count
            await read_xhtml(body, PDF)
            times.append(time.thread_time() - started)
        return min(times)

    small = await cost(512 * 1024)
    assert await cost(4 * 1024 * 1024) <= 16 * max(small, 0.005)


# --- criterion 9: recorded answers give the same bytes under any hash seed ------------------------

SCRIPT = """
import asyncio, hashlib, pathlib, sys
from brain.extraction.document_codec import encode
from brain.extraction.result import ExtractionResult
from brain.extraction.tika_xhtml import document_of, parse_xhtml
async def read_xhtml(body, essence):
    return await document_of(await parse_xhtml(body, essence))
for path in sorted(pathlib.Path(sys.argv[1]).glob("*.xhtml")):
    essence = {"pdf": "application/pdf", "ppt": "application/vnd.ms-powerpoint"}.get(path.stem)
    essence = essence or "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    document = asyncio.run(read_xhtml(path.read_bytes(), essence))
    result = ExtractionResult("0" * 64, "application/pdf", "tika", "1", document)
    print(path.name, hashlib.sha256(encode(result)).hexdigest())
"""


def test_recorded_answers_are_read_the_same_under_three_hash_seeds() -> None:
    outputs = {
        subprocess.run(
            [sys.executable, "-c", SCRIPT, str(RECORDED)],
            env={"PYTHONHASHSEED": seed, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("0", "1", "2")
    }
    assert len(outputs) == 1
    assert len(outputs.pop().splitlines()) == 11


@pytest.mark.parametrize("name", ["pptx", "ppt", "odp"])
async def test_what_the_recorded_decks_give(name: str) -> None:
    document = await read_xhtml(recorded(name), inputs()[name][0] if name != "ppt" else PPT)
    if name == "pptx":  # Tika 4.3.0 marks no .pptx notes: they are outside the slides
        assert document.layout == "slides"
        assert lost(document) == [("slide=1", "unsupported"), ("slide=3", "unsupported")]
        assert not [e for e in document.elements if "Speaker" in e.text]
    elif name == "ppt":
        assert [s for s in seen(document) if s[0] == "notes"] == [
            ("notes", "slide=1/notes", "Speaker note 1"),
            ("notes", "slide=3/notes", "Speaker note 3"),
        ]
    else:  # and no .odp slide: the words are kept, without a slide number
        assert document.layout == "sections"
        assert "Title of slide 3" in [e.text for e in document.elements]
