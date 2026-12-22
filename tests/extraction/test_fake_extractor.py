"""The fake extractor (M07-1 criterion 10). Every fixture here is synthetic."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from brain.extraction import (
    Document,
    Element,
    ExtractionFailure,
    ExtractionRequest,
    Extractors,
    LineAnchor,
    PageAnchor,
    PartFailure,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
    encode,
    run,
)
from brain.extraction.fake_extractor import FakeExtractor

pytestmark = pytest.mark.anyio

MEDIA = "text/x-brain-fake"
FAKE = Extractors([FakeExtractor()]).candidates(MEDIA)[0]

# Synthetic fixtures, one per layout.
PAGED = """layout paged
// synthetic
at page=1
h1 Report
text First paragraph.
table a|b;c|d
at page=2
h2 Part
text  Second  paragraph \x20
at page=3
lost unreadable
at page=4
text Last page
"""
SLIDES = """layout slides
at slide=1
h1 Welcome
notes Say hello
at slide=2
table x|y
notes Closing words
"""
SECTIONS = """layout sections
h1 One
text alpha
h2 One.One
text beta
text gamma
h2 One.Two
h1 Two
text delta
lost ocr_unreadable
"""
LINES = """layout lines
at lines=1-3
text def f():
at lines=5
h1 # Title
at lines=9-12
lost too_large
"""
SHEETS = """layout sheets
at sheet=Sales%20Q1!A1:C2
sheet a|b|c;1|2
at sheet=a%2Fb!B2
sheet x
lost unsupported
"""


async def extract(source: str | bytes, media_type: str = MEDIA, **limits: Any) -> Any:
    content = source.encode() if isinstance(source, str) else source
    options: dict[str, Any] = {"max_bytes": 1_000_000, "timeout": 5.0} | limits
    return await run(FAKE, ExtractionRequest(content, media_type), **options)


def failure_of(result: Any) -> str:
    assert isinstance(result.outcome, ExtractionFailure)
    return result.outcome.reason


async def test_paged_fixture_gives_exactly_the_expected_elements() -> None:
    result = await extract(PAGED)
    s1, s11 = SectionAnchor((1,)), SectionAnchor((1, 1))
    assert result.outcome == Document(
        "paged",
        (
            Element("heading", PageAnchor(1, 1), s1, "Report", 1),
            Element("text", PageAnchor(1, 1), s1, "First paragraph."),
            Element("table", PageAnchor(1, 1), s1, "", None, (("a", "b"), ("c", "d"))),
            Element("heading", PageAnchor(2, 2), s11, "Part", 2),
            Element("text", PageAnchor(2, 2), s11, " Second  paragraph  "),
            Element("text", PageAnchor(4, 4), s11, "Last page"),
        ),
        (PartFailure(PageAnchor(3, 3), "unreadable"),),
    )
    assert result.outcome.keys() == (
        "page=1#1",
        "page=1#2",
        "page=1#3",
        "page=2#1",
        "page=2#2",
        "page=4#1",
    )
    assert (result.extractor, result.extractor_version) == ("fake", "1")


async def test_a_part_failure_leaves_the_other_pages() -> None:
    result = await extract(PAGED)
    pages = {e.anchor.first for e in result.outcome.elements}
    assert pages == {1, 2, 4}
    assert [f.anchor for f in result.outcome.part_failures] == [PageAnchor(3, 3)]


async def test_slides_fixture_with_speaker_notes() -> None:
    result = await extract(SLIDES)
    s1 = SectionAnchor((1,))
    assert result.outcome == Document(
        "slides",
        (
            Element("heading", SlideAnchor(1, False), s1, "Welcome", 1),
            Element("notes", SlideAnchor(1, True), s1, "Say hello"),
            Element("table", SlideAnchor(2, False), s1, "", None, (("x", "y"),)),
            Element("notes", SlideAnchor(2, True), s1, "Closing words"),
        ),
    )
    assert result.outcome.keys() == ("slide=1#1", "slide=1/notes#1", "slide=2#1", "slide=2/notes#1")


async def test_slides_notes_without_text_are_corrupt() -> None:
    assert (
        failure_of(await extract(SLIDES.replace("notes Closing words\n", "notes\n"))) == "corrupt"
    )


async def test_sections_fixture_uses_section_paths_as_anchors() -> None:
    result = await extract(SECTIONS)
    one, one_one, one_two, two = (
        SectionAnchor((1,)),
        SectionAnchor((1, 1)),
        SectionAnchor((1, 2)),
        SectionAnchor((2,)),
    )
    assert result.outcome == Document(
        "sections",
        (
            Element("heading", one, one, "One", 1),
            Element("text", one, one, "alpha"),
            Element("heading", one_one, one_one, "One.One", 2),
            Element("text", one_one, one_one, "beta"),
            Element("text", one_one, one_one, "gamma"),
            Element("heading", one_two, one_two, "One.Two", 2),
            Element("heading", two, two, "Two", 1),
            Element("text", two, two, "delta"),
        ),
        (PartFailure(two, "ocr_unreadable"),),
    )
    assert result.outcome.keys()[3:5] == ("section=1.1#2", "section=1.1#3")


async def test_sections_preamble() -> None:
    source = "layout sections\nat section=0\ntext a\ntext b\nh1 One\ntext c\n"
    result = await extract(source)
    one = SectionAnchor((1,))
    preamble = SectionAnchor((0,))
    assert result.outcome == Document(
        "sections",
        (
            Element("text", preamble, None, "a"),
            Element("text", preamble, None, "b"),
            Element("heading", one, one, "One", 1),
            Element("text", one, one, "c"),
        ),
    )
    assert result.outcome.keys() == ("section=0#1", "section=0#2", "section=1#1", "section=1#2")


async def test_sections_preamble_without_a_heading_and_a_lost_part() -> None:
    result = await extract("layout sections\nat section=0\ntable a|b\nlost unreadable\n")
    preamble = SectionAnchor((0,))
    assert result.outcome == Document(
        "sections",
        (Element("table", preamble, None, "", None, (("a", "b"),)),),
        (PartFailure(preamble, "unreadable"),),
    )


async def test_lines_fixture() -> None:
    result = await extract(LINES)
    assert result.outcome == Document(
        "lines",
        (
            Element("text", LineAnchor(1, 3), None, "def f():"),
            Element("heading", LineAnchor(5, 5), SectionAnchor((1,)), "# Title", 1),
        ),
        (PartFailure(LineAnchor(9, 12), "too_large"),),
    )


async def test_sheets_fixture() -> None:
    result = await extract(SHEETS)
    assert result.outcome == Document(
        "sheets",
        (
            Element(
                "sheet",
                SheetAnchor("Sales Q1", 1, 1, 2, 3),
                None,
                "",
                None,
                (("a", "b", "c"), ("1", "2")),
            ),
            Element("sheet", SheetAnchor("a/b", 2, 2, 2, 2), None, "", None, (("x",),)),
        ),
        (PartFailure(SheetAnchor("a/b", 2, 2, 2, 2), "unsupported"),),
    )
    assert result.outcome.keys() == ("sheet=Sales%20Q1!A1:C2#1", "sheet=a%2Fb!B2#1")


@pytest.mark.parametrize("reason", ["unsupported_media_type", "too_large", "encrypted", "corrupt"])
async def test_every_adapter_failure(reason: str) -> None:
    assert failure_of(await extract(f"fail {reason}\n")) == reason


@pytest.mark.parametrize("reason", ["unreadable", "ocr_unreadable", "unsupported", "too_large"])
async def test_every_part_failure_reason(reason: str) -> None:
    result = await extract(f"layout paged\nat page=1\nlost {reason}\n")
    assert [f.reason for f in result.outcome.part_failures] == [reason]


BAD_INPUT = [
    b"",
    b"\xff\xfe",
    b"nonsense",
    b"layout other\n",
    b"layout paged\nunknown x\n",
    b"layout paged\ntext no anchor\n",
    b"layout paged\nat page=0\n",
    b"layout paged\nat nonsense\ntext x\n",
    b"layout paged\nat slide=1\ntext x\n",
    b"layout paged\nat page=1\ntext \x00\n",
    b"layout paged\nat page=1\ntext\n",
    b"layout paged\nat page=1\nh7 x\n",
    b"layout paged\nat page=1\nnotes x\n",
    b"layout sections\ntext before any heading\n",
    b"layout sections\nat section=1\n",
    b"layout sections\nat section=00\ntext x\n",
    b"layout sections\nh1 One\nat section=0\ntext after a heading\n",
    b"layout sections\nat section=0\nh1 One\nat page=1\ntext x\n",
    b"layout paged\nat section=0\ntext x\n",
    b"layout sheets\nat page=1\nsheet a\n",
    b"fail nonsense\n",
    b"fail\n",
    b"fault\n",
    b"layout slides\nat slide=1/notes\ntext x\n",
]


@pytest.mark.parametrize("data", BAD_INPUT)
async def test_invalid_input_is_a_corrupt_failure_never_an_exception(data: bytes) -> None:
    assert failure_of(await extract(data)) == "corrupt"


async def test_faults_give_the_guards_failures() -> None:
    assert failure_of(await extract("fault raise\n")) == "extractor_error"
    async with asyncio.timeout(3):
        assert failure_of(await extract("fault hang\n", timeout=0.05)) == "timeout"
    assert failure_of(await extract("fault invalid\n")) == "invalid_output"


async def test_only_the_fake_media_type_is_taken() -> None:
    assert failure_of(await extract(PAGED, "text/plain")) == "unsupported_media_type"
    assert FakeExtractor.media_types == frozenset({MEDIA})
    assert (FakeExtractor.name, FakeExtractor.family) == ("fake", "fake")


async def test_too_many_elements_are_an_output_too_large_failure() -> None:
    data = "layout paged\nat page=1\n" + "text x\n" * 200_001
    assert failure_of(await extract(data, max_bytes=10_000_000)) == "output_too_large"


async def test_extracting_twice_gives_identical_bytes_and_no_state_is_kept() -> None:
    for source in (PAGED, SLIDES.replace("notes\n", "notes n\n"), SECTIONS, LINES, SHEETS):
        first = encode(await extract(source))
        await extract(PAGED)
        assert encode(await extract(source)) == first


SCRIPT = """
import asyncio, hashlib, sys
from brain.extraction import ExtractionRequest, Extractors, encode, run
from brain.extraction.fake_extractor import FakeExtractor

source = sys.stdin.buffer.read()
info = Extractors([FakeExtractor()]).candidates("text/x-brain-fake")[0]
request = ExtractionRequest(source, "text/x-brain-fake")
result = asyncio.run(run(info, request, max_bytes=1_000_000, timeout=5.0))
sys.stdout.write(hashlib.sha256(encode(result)).hexdigest())
"""


REASONS = ["unreadable", "ocr_unreadable", "unsupported", "too_large"] * 3


def digest_with_seed(seed: str, source: str) -> str:
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONHASHSEED"}
    environment["PYTHONHASHSEED"] = seed
    root = Path(__file__).resolve().parents[2]
    environment["PYTHONPATH"] = str(root / "src")
    done = subprocess.run(
        [sys.executable, "-I", "-c", SCRIPT],
        input=source.encode(),
        capture_output=True,
        env=environment,
        timeout=60,
        check=True,
    )
    return done.stdout.decode()


def test_output_is_the_same_under_different_hash_seeds() -> None:
    lost = "".join(f"at page={n}\nlost {r}\n" for n, r in enumerate(REASONS, start=10))
    source = PAGED + "at page=7\nh3 Deep\ntext more\n" + lost
    digests = {digest_with_seed(seed, source) for seed in ("0", "1", "12345", "random")}
    assert len(digests) == 1
