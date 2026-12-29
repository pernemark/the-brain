"""The adapter against the Tika stand-in (M07-4 criteria 8, 9 and 10). The stand-in runs with
``scripts/dev/tika/tika-config.json``, as ``compose.yaml`` mounts it. Synthetic documents only."""

from __future__ import annotations

import httpx
import pytest

from brain.config import Settings
from brain.extraction import extract_job
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.document_codec import encode
from brain.extraction.extractor import ExtractionRequest, Extractor, Extractors
from brain.extraction.extractor_guard import run
from brain.extraction.records import extraction_for, load_document
from brain.extraction.result import ExtractionFailure, ExtractionResult
from brain.extraction.text_extractors import TextExtractor
from brain.extraction.tika_extractor import TikaExtractor
from brain.testing import services
from tests.extraction.child_adapter import DoclingExtractor
from tests.extraction.child_adapter import production_extractors as with_child
from tests.extraction.job_support import PLAIN, World, job
from tests.extraction.tika_inputs import (
    EMAIL,
    MAIL_BODY,
    PDF,
    PPTX,
    THREE_PAGES,
    corrupt_pdf,
    inputs,
    mail_with,
    pdf,
    pptx,
)

pytestmark = pytest.mark.anyio


def url() -> str:
    return services.require(services.TIKA_URL)


async def extract(media_type: str, content: bytes) -> ExtractionResult:
    selected = Extractors((TikaExtractor(url()),)).candidates(media_type)[0]
    request = ExtractionRequest(content, media_type)
    return await run(selected, request, max_bytes=10_000_000, timeout=120.0)


def test_the_stand_in_is_the_pinned_version() -> None:
    assert httpx.get(f"{url()}/version", trust_env=False).content == b"Apache Tika 4.3.0"


SLIDES = [
    (f"text slide={n}", f"{part} of slide {n}") for n in (1, 2, 3) for part in ("Title", "Body")
]

EXPECTED: dict[str, tuple[str, list[tuple[str, str]], list[str]]] = {
    "pdf": ("paged", [(f"text page={n}", t) for n, t in enumerate(THREE_PAGES, start=1)], []),
    "docx": (
        "sections",
        [
            ("text section=0", "Preamble before any heading."),
            ("heading section=1", "Widgets"),
            ("text section=1", "Widgets are invented things."),
            ("heading section=1.1", "Sizes"),
            ("text section=1.1", "Small and large."),
            ("heading section=2", "Gadgets"),
            ("table section=2", "Name|Count sprocket|7"),
            ("text section=2", "Closing words."),
        ],
        [],
    ),
    "pptx": ("slides", SLIDES, ["slide=1 unsupported", "slide=3 unsupported"]),
    "odt": (
        "sections",
        [
            ("text section=0", "Preamble of the open document."),
            ("heading section=1", "Orchards"),
            ("text section=1", "Apples grow here."),
            ("heading section=1.1", "Pears"),
            ("text section=1.1", "Pears grow too."),
        ],
        [],
    ),
    "odp": (
        "sections",
        [("text section=0", "Words of page 1"), ("text section=0", "Words of page 2")],
        [],
    ),
    "rtf": (
        "sections",
        [
            ("text section=0", "A first invented paragraph."),
            ("text section=0", "A second invented paragraph."),
        ],
        [],
    ),
    "eml": ("sections", [("text section=0", "The invented meeting moves to the orchard.")], []),
}


@pytest.mark.parametrize("name", list(EXPECTED))
async def test_each_input_gives_its_layout_anchors_and_texts(name: str) -> None:
    result = await extract(*inputs()[name])
    document = result.outcome
    assert not isinstance(document, ExtractionFailure)
    layout, elements, failures = EXPECTED[name]
    assert document.layout == layout
    assert [
        (
            f"{e.kind} {anchor_text(e.anchor)}",
            e.text or " ".join("|".join(row) for row in e.rows or ()),
        )
        for e in document.elements
    ] == elements
    assert [f"{anchor_text(f.anchor)} {f.reason}" for f in document.part_failures] == failures
    assert encode(await extract(*inputs()[name])) == encode(result)


@pytest.mark.parametrize(
    "content", [pdf(THREE_PAGES, password="invented"), corrupt_pdf()], ids=["encrypted", "corrupt"]
)
async def test_an_encrypted_or_corrupt_pdf_is_corrupt(content: bytes) -> None:
    assert (await extract(PDF, content)).outcome == ExtractionFailure("corrupt")


@pytest.mark.parametrize(
    ("media_type", "attached", "words"),
    [(PDF, pdf(THREE_PAGES), "Alpha page text"), (PPTX, pptx(), "Title of slide 1")],
    ids=["pdf", "pptx"],
)
async def test_a_mail_keeps_its_body_and_an_attachment_gives_it_no_pages(
    media_type: str, attached: bytes, words: str
) -> None:
    document = (await extract(EMAIL, mail_with(media_type, attached))).outcome
    assert not isinstance(document, ExtractionFailure)
    assert document.layout == "sections"
    assert {anchor_text(e.anchor) for e in document.elements} == {"section=0"}
    texts = [e.text for e in document.elements]
    assert MAIL_BODY in texts
    assert words in texts
    assert document.part_failures == ()


@pytest.mark.parametrize(
    ("media_type", "content", "anchors"),
    [
        (PDF, pdf(("Outer page",), attach=pdf(THREE_PAGES)), {"page=1"}),
        (PPTX, pptx(attach=pptx()), {"slide=1", "slide=2", "slide=3"}),
    ],
    ids=["pdf", "pptx"],
)
async def test_an_embedded_document_adds_no_page_or_slide(
    media_type: str, content: bytes, anchors: set[str]
) -> None:
    document = (await extract(media_type, content)).outcome
    assert not isinstance(document, ExtractionFailure)
    assert {anchor_text(e.anchor) for e in document.elements} == anchors
    own = "Outer page" if media_type == PDF else "Title of slide 1"
    assert [e.text for e in document.elements].count(own) == 1


async def test_the_job_extracts_with_the_production_adapters(world: World) -> None:
    world.settings = Settings(tika_endpoint=url())
    extractors = with_child(world.settings)
    made = inputs()
    revisions = {}
    source = await world.source()
    for name, extractor in (("pdf", "tika"), ("odt", "tika"), ("docx", "docling")):
        media_type, content = made[name]
        _, revision = await world.add(source, name, content, media_type=media_type)
        revisions[revision] = (extractor, media_type, content)
    _, revision = await world.add(source, "text", b"plain words\n", media_type=PLAIN)
    revisions[revision] = ("text", PLAIN, b"plain words\n")

    await extract_job.build_handler(world.env, extractors)(job(source))

    for revision, (name, media_type, content) in revisions.items():
        async with world.connect() as conn:
            record = await extraction_for(conn, revision)
        assert record is not None
        assert record.extractor == name
        adapters_by_name: dict[str, Extractor] = {
            "tika": TikaExtractor(url()),
            "docling": DoclingExtractor(),
            "text": TextExtractor(),
        }
        adapter = adapters_by_name[name]
        expected = await adapter.extract(ExtractionRequest(content, media_type))
        assert await load_document(world.store, record) == expected
