"""The adapter's OCR route against a fake Tika (M07-6 decisions 4 to 7): when it is asked, what is
taken from its answer, what is said of a page it did not read, and the bounds of an image."""

from __future__ import annotations

import asyncio
import logging
import tracemalloc

import httpx
import pytest

from brain.extraction import tika_policy
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.document import Document
from brain.extraction.document_codec import encode
from brain.extraction.errors import ExtractorUnavailable
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.ocr_pages_calc import merge_ocr, pages_needing_ocr
from brain.extraction.result import ExtractionFailure, ExtractionResult
from brain.extraction.tika_xhtml import parse_xhtml
from tests.extraction.ocr_inputs import png_header
from tests.extraction.test_image_header import saved
from tests.extraction.tika_support import FakeTika, xhtml

pytestmark = pytest.mark.anyio

PDF = "application/pdf"
TEXT = "A page with its own text."
SECRET = "Secretive scanned words."


def page(*paragraphs: str) -> str:
    return '<div class="page">' + "".join(f"<p>{p}</p>" for p in paragraphs) + "</div>"


def read_page(words: str = "") -> str:
    return f'<div class="page"><div class="ocr">{words}</div></div>'


async def extract(
    fake: FakeTika, media_type: str = PDF, content: bytes = b"%PDF-1.4 synthetic"
) -> Document | ExtractionFailure:
    return await fake.adapter().extract(ExtractionRequest(content, media_type))


def text_of(document: Document | ExtractionFailure) -> list[tuple[str, str]]:
    assert isinstance(document, Document)
    return [(anchor_text(e.anchor), e.text) for e in document.elements]


def lost(document: Document | ExtractionFailure) -> list[tuple[str, str]]:
    assert isinstance(document, Document)
    return [(anchor_text(f.anchor), f.reason) for f in document.part_failures]


def pdf_fake(ordinary: str, ocr: str = "") -> FakeTika:
    fake = FakeTika()
    fake.body = xhtml(ordinary)
    fake.ocr_body = xhtml(ocr)
    return fake


# --- which request is made ------------------------------------------------------------------------


async def test_a_pdf_with_text_on_every_page_makes_one_request() -> None:
    fake = pdf_fake(page(TEXT) + page(TEXT))
    assert lost(await extract(fake)) == []
    assert fake.paths() == ["/tika-canary/tika/xml"]


async def test_no_other_document_is_asked_twice() -> None:
    for media_type in ("application/vnd.oasis.opendocument.text", "message/rfc822"):
        fake = pdf_fake("<p>x</p>")
        await extract(fake, media_type)
        assert fake.paths() == ["/tika-canary/tika/xml"]


@pytest.mark.parametrize(
    ("words", "asked"),
    [("123456789", True), ("1234567890", False), ("1 2 3 4 5 6 7 8 9", True), ("", True)],
)
async def test_a_page_needs_ocr_under_ten_visible_characters(words: str, asked: bool) -> None:
    fake = pdf_fake(page(TEXT) + page(words))
    await extract(fake)
    assert (fake.puts() == 2) is asked


async def test_bookmarks_do_not_hide_a_scan_on_the_last_page() -> None:
    bookmarks = "<ul><li>A long title of a chapter</li></ul>"
    fake = pdf_fake(
        page(TEXT) + page() + bookmarks, page(TEXT) + read_page("Read words") + bookmarks
    )
    document = await extract(fake)
    assert text_of(document) == [("page=1", TEXT), ("page=2", "Read words")]
    assert lost(document) == [("page=2", "unsupported")]  # the bookmarks, as before


# --- what is taken --------------------------------------------------------------------------------


async def test_only_the_pages_that_need_it_take_the_answer_of_ocr() -> None:
    ordinary = page(TEXT) + page() + page("7") + page() + page(TEXT, "Second part.")
    ocr = (
        page("changed by the second reading")
        + read_page("Scan of the second page")
        + read_page("Scan beside the number")
        + read_page()
        + page("changed too")
    )
    before = await extract(pdf_fake(page(TEXT) + page(TEXT, "Second part.")))
    document = await extract(pdf_fake(ordinary, ocr))
    assert text_of(document) == [
        ("page=1", TEXT),
        ("page=2", "Scan of the second page"),
        ("page=3", "Scan beside the number"),
        ("page=5", TEXT),
        ("page=5", "Second part."),
    ]
    assert lost(document) == [("page=4", "no_text")]  # read, and nothing there
    assert isinstance(before, Document)
    assert isinstance(document, Document)
    assert document.elements[0] == before.elements[0]


async def test_a_page_of_which_ocr_read_nothing_keeps_what_it_had() -> None:
    document = await extract(pdf_fake(page(TEXT) + page("7"), page(TEXT) + read_page()))
    assert text_of(document) == [("page=1", TEXT), ("page=2", "7")]
    assert lost(document) == []


async def test_pages_after_the_fiftieth_are_not_read() -> None:
    ordinary = page() * 51
    ocr = "".join(read_page(f"words {n}") for n in range(1, 51)) + page()
    document = await extract(pdf_fake(ordinary, ocr))
    assert len(text_of(document)) == 50
    assert lost(document) == [("page=51", "ocr_unreadable")]
    assert isinstance(document, Document)
    result = ExtractionResult("0" * 64, PDF, "tika", "3", document)
    assert result.pages_without_text == 1
    assert encode(result)


async def test_runs_of_the_two_reasons_stay_apart() -> None:
    ocr = read_page() + read_page() + page() + page()
    document = await extract(pdf_fake(page() * 4, ocr))
    assert lost(document) == [("page=1-2", "no_text"), ("page=3-4", "ocr_unreadable")]


# --- cuts and order -------------------------------------------------------------------------------


async def test_pages_behind_the_cut_of_the_ordinary_route_are_not_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("brain.extraction.tika_blocks_calc.MAX_ELEMENTS", 2)
    body = page(TEXT) + page() + page(TEXT, TEXT) + page()
    reader = await parse_xhtml(xhtml(body), PDF)
    assert reader.cut is not None
    assert pages_needing_ocr(reader) == (2,)


async def test_pages_from_where_the_answer_of_ocr_was_cut_are_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("brain.extraction.tika_blocks_calc.MAX_ELEMENTS", 2)
    ocr = (
        read_page("<p>First scan</p>")
        + read_page("<p>Second scan</p><p>Over the bound</p>")
        + read_page("<p>Third scan</p>")
    )
    document = await extract(pdf_fake(page() * 3, ocr))
    assert text_of(document) == [("page=1", "First scan")]
    assert lost(document) == [("page=2-3", "ocr_unreadable")]


async def test_what_the_merge_cuts_off_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither answer is over the bound alone; the two together are."""
    monkeypatch.setattr("brain.extraction.ocr_pages_calc.MAX_ELEMENTS", 1)
    document = await extract(pdf_fake(page(TEXT) + page(), page() + read_page("Read words")))
    assert text_of(document) == [("page=1", TEXT)]
    assert ("page=2", "too_large") in lost(document)


async def test_what_follows_a_page_stays_behind_what_ocr_read_of_it() -> None:
    after = "<p>Outside every page.</p>"
    reader = await parse_xhtml(xhtml(page(TEXT) + page() + after), PDF)
    ocr = await parse_xhtml(xhtml(page() + read_page("<p>One scan</p><p>Two scan</p>")), PDF)
    merged = merge_ocr(reader, (2,), ocr)
    assert [b.text for b in merged.blocks] == [TEXT, "One scan", "Two scan", "Outside every page."]


# --- a failed OCR ---------------------------------------------------------------------------------


def refused(status: int, body: bytes = b"") -> FakeTika:
    fake = pdf_fake(page(TEXT) + page("7") + page())
    fake.ocr_status = status
    fake.ocr_body = body
    return fake


@pytest.mark.parametrize(
    "fake",
    [
        refused(422, xhtml(page() * 3)),
        refused(415),
        refused(413),
        refused(503, b'{"status":"TIMEOUT"}'),
        refused(503, b'{"status":"OOM"}'),
        refused(503, b'{"status":"UNSPECIFIED_CRASH"}'),
        refused(200, b"<html"),
        refused(418),
    ],
    ids=["422", "415", "413", "timeout", "oom", "crash", "bad-xml", "unexplained"],
)
async def test_a_failed_ocr_never_costs_the_text_of_the_ordinary_route(fake: FakeTika) -> None:
    document = await extract(fake)
    assert text_of(document) == [("page=1", TEXT), ("page=2", "7")]
    assert lost(document) == [("page=2-3", "ocr_unreadable")]
    assert fake.puts() == 2


async def test_an_answer_over_its_bound_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = pdf_fake(page(TEXT) + page(), page(TEXT) + read_page("x" * 3000))
    monkeypatch.setattr("brain.extraction.tika_extractor.MAX_TIKA_RESPONSE_BYTES", 1000)
    assert lost(await extract(fake)) == [("page=2", "ocr_unreadable")]


async def test_an_ordinary_route_over_sixty_seconds_is_not_asked_again() -> None:
    fake = pdf_fake(page(TEXT) + page())
    fake.takes = tika_policy.OCR_ONLY_AFTER_SECONDS
    document = await extract(fake)
    assert fake.puts() == 1
    assert text_of(document) == [("page=1", TEXT)]
    assert lost(document) == [("page=2", "ocr_unreadable")]


async def test_a_preset_that_does_not_answer_in_time_is_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tika_policy, "OCR_EXCHANGE_SECONDS", 0.05)
    fake = pdf_fake(page(TEXT) + page())

    async def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(tika_policy.OCR_PATH):
            await asyncio.sleep(30)
        return fake.handle(request)

    adapter = fake.adapter()
    adapter._transport = httpx.MockTransport(slow)
    document = await adapter.extract(ExtractionRequest(b"%PDF", PDF))
    assert text_of(document) == [("page=1", TEXT)]
    assert lost(document) == [("page=2", "ocr_unreadable")]


@pytest.mark.parametrize(
    "fails",
    [
        httpx.ConnectError("gone"),
        429,
        500,
        (503, b'{"status":"busy"}'),
    ],
    ids=["gone", "429", "500", "busy"],
)
async def test_a_service_that_cannot_be_used_is_tried_again(fails: object) -> None:
    fake = pdf_fake(page(TEXT) + page())
    if isinstance(fails, Exception):
        fake.ocr_fails = fails
    elif isinstance(fails, int):
        fake.ocr_status = fails
    else:
        fake.ocr_status, fake.ocr_body = fails  # type: ignore[misc]
    with pytest.raises(ExtractorUnavailable):
        await extract(fake)


async def test_the_log_holds_no_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    for fake in (refused(422, xhtml(SECRET)), refused(200, b"<" + SECRET.encode())):
        await extract(fake)
    assert SECRET not in caplog.text
    assert TEXT not in caplog.text


# --- images ---------------------------------------------------------------------------------------


def image_fake(body: str = '<div class="ocr">Words of a picture</div>') -> FakeTika:
    fake = FakeTika()
    fake.ocr_body = xhtml(body)
    return fake


@pytest.mark.parametrize("media_type", ["image/png", "image/jpeg"])
async def test_an_image_goes_to_the_preset_alone_and_is_one_page(media_type: str) -> None:
    fake = image_fake()
    document = await extract(fake, media_type, png_header(200, 100))
    assert isinstance(document, Document)
    assert document.layout == "paged"
    assert text_of(document) == [("page=1", "Words of a picture")]
    assert fake.paths() == ["/tika-canary/tika/preset/ocr/xml"]
    put = fake.requests[-1]
    assert put.headers["content-type"] == "image/png"  # what the signature says, not the source


async def test_a_jpeg_is_sent_as_a_jpeg() -> None:
    fake = image_fake()
    await extract(fake, "image/jpeg", saved("JPEG", 321, 123))
    assert fake.requests[-1].headers["content-type"] == "image/jpeg"


async def test_an_image_without_text_says_so() -> None:
    document = await extract(image_fake('<div class="ocr" />'), "image/png", png_header(800, 600))
    assert text_of(document) == []
    assert lost(document) == [("page=1", "no_text")]


@pytest.mark.parametrize(("width", "height"), [(199, 100), (200, 99), (16, 16), (5000, 40)])
async def test_a_small_image_is_not_given_to_the_engine(width: int, height: int) -> None:
    fake = image_fake()
    document = await extract(fake, "image/png", png_header(width, height))
    assert lost(document) == [("page=1", "no_text")]
    assert text_of(document) == []
    assert fake.requests == []


@pytest.mark.parametrize(
    ("width", "height"),
    [(20_001, 100), (200, 20_001), (6_325, 6_325), (100_000, 100_000), (20_000, 2_001)],
)
async def test_an_image_over_an_upper_bound_is_not_given_to_the_engine(
    width: int, height: int
) -> None:
    fake = image_fake()
    content = png_header(width, height)
    tracemalloc.start()
    try:
        document = await extract(fake, "image/png", content)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert lost(document) == [("page=1", "ocr_unreadable")]
    assert text_of(document) == []
    assert fake.requests == []
    assert peak < 1_000_000


async def test_an_image_at_the_upper_bounds_is_read() -> None:
    for width, height in ((20_000, 2_000), (6_325, 6_324)):
        fake = image_fake()
        await extract(fake, "image/png", png_header(width, height))
        assert fake.puts() == 1


@pytest.mark.parametrize("content", [b"", b"II*\x00tiff", b"\x89PNG\r\n\x1a\n", b"\xff\xd8junk"])
async def test_an_image_that_says_no_size_is_a_failure_of_the_document(content: bytes) -> None:
    fake = image_fake()
    assert await extract(fake, "image/png", content) == ExtractionFailure("corrupt")
    assert fake.requests == []


async def test_a_damaged_image_is_a_failure_of_the_document() -> None:
    fake = image_fake()
    fake.ocr_status = 422
    assert await extract(fake, "image/png", png_header(800, 600)) == ExtractionFailure("corrupt")


async def test_an_image_the_engine_did_not_finish_is_not_read() -> None:
    fake = image_fake()
    fake.ocr_status, fake.ocr_takes = 422, tika_policy.OCR_TIMEOUT_SECONDS
    document = await extract(fake, "image/png", png_header(800, 600))
    assert lost(document) == [("page=1", "ocr_unreadable")]


async def test_a_service_that_is_gone_is_tried_again_for_an_image() -> None:
    fake = image_fake()
    fake.version = httpx.ConnectError("gone")
    with pytest.raises(ExtractorUnavailable):
        await extract(fake, "image/png", png_header(800, 600))
