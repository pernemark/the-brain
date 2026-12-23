"""The adapters leave the event loop free, run in linear time and give the same bytes every time
(M07-3 criteria 9 to 11)."""

from __future__ import annotations

import asyncio
import gc
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from brain.extraction import Document, ExtractionFailure, ExtractionRequest, Extractor
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.text_extractors import CodeExtractor, TextExtractor
from tests.extraction.adapter_support import SliceClock, encoded, result_of
from tests.extraction.shapes import KIB, MIB, shapes

pytestmark = pytest.mark.anyio

ADAPTERS: dict[str, tuple[type[Extractor], str]] = {
    "text": (TextExtractor, "text/plain"),
    "code": (CodeExtractor, "text/x-python"),
    "markdown": (MarkdownExtractor, "text/markdown"),
    "html": (HtmlExtractor, "text/html"),
}
SHAPES = [(name, shape) for name in ADAPTERS for shape in shapes(name, KIB)]


def long_input(name: str) -> bytes:
    """8 MiB that stays inside every model bound and takes far longer than the time-out below on
    any machine: its cost is in the number of lines."""
    unit = "<p>" + "x\n" * 500 + "</p>\n" if name == "html" else "x\n"
    return (unit * (8 * MIB // len(unit) + 1))[: 8 * MIB].encode()


@pytest.mark.parametrize("name", list(ADAPTERS))
async def test_the_loop_is_free_during_an_extraction(name: str) -> None:
    adapter, media_type = ADAPTERS[name]
    content = long_input(name)
    turns = 0

    async def tick() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    ticker = asyncio.create_task(tick())
    try:
        # the adapter alone: the guard's rebuild runs in a thread and would supply turns
        document = await adapter().extract(ExtractionRequest(content, media_type))
    finally:
        ticker.cancel()
    assert type(document) is Document
    assert turns >= 100


@pytest.mark.parametrize("name", list(ADAPTERS))
async def test_a_time_out_stops_the_extraction(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, media_type = ADAPTERS[name]
    content = long_input(name)
    clock = SliceClock(monkeypatch)
    await adapter().extract(ExtractionRequest(content, media_type))
    whole = clock.slices
    assert whole >= 100
    result = await result_of(adapter(), content, media_type, timeout=5)
    assert result.outcome == ExtractionFailure("timeout")
    assert clock.slices - whole <= 8


async def seconds(name: str, content: bytes, runs: int) -> float:
    """The fastest of ``runs`` extractions through the adapter as a whole, slicing included, in
    CPU time of this thread (no adapter works in another), which leaves out waiting for a core."""
    adapter, media_type = ADAPTERS[name]
    request = ExtractionRequest(content, media_type)
    best = float("inf")
    for _ in range(runs):
        gc.collect()
        started = time.thread_time()
        document = await adapter().extract(request)
        best = min(best, time.thread_time() - started)
        assert type(document) is Document
        if best >= 10:
            break  # already too slow: no need to run it again
    return best


@pytest.mark.parametrize(("name", "shape"), SHAPES)
async def test_the_time_is_linear_in_the_input(name: str, shape: str) -> None:
    small = await seconds(name, shapes(name, 512 * KIB)[shape], 3)
    assert small < 10  # a quadratic scanner stops here, before the larger input
    large = await seconds(name, shapes(name, 4 * MIB)[shape], 2)
    assert large <= 16 * small


@pytest.mark.parametrize(("name", "shape"), SHAPES)
async def test_eight_mebibytes_take_under_ten_seconds(name: str, shape: str) -> None:
    assert await seconds(name, shapes(name, 8 * MIB)[shape], 1) < 10


def test_a_failed_tag_match_does_not_backtrack() -> None:
    """In a process of its own, since a backtracking pattern never gives the thread back."""
    script = (
        "from brain.extraction.html_tokens_calc import Tokens\n"
        "for unit in ('x', ' ', '= ', '=\"\"'):\n"
        "    list(Tokens('<a ' + unit * 40))\n"
    )
    subprocess.run([sys.executable, "-c", script], env=environment("0"), timeout=20, check=True)


FIXTURES = {
    "text": b"one\r\ntwo\n\nthree\n",
    "code": b"import sys\n\n\ndef main() -> None:\n    sys.exit()\n",
    "markdown": b"---\na: b\n---\n# A\ntext\n\nB\n=\n```\n# c\n```\n",
    "html": b"<h1>A</h1><p>b &amp; c</p><table><tr><td>d</table><object>e",
}
SCRIPT = """
import asyncio, hashlib, sys
from brain.extraction import ExtractionRequest, Extractors, encode, run
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.text_extractors import CodeExtractor, TextExtractor

async def main() -> None:
    kind, media_type = sys.argv[1], sys.argv[2]
    adapter = {"text": TextExtractor, "code": CodeExtractor, "markdown": MarkdownExtractor,
               "html": HtmlExtractor}[kind]()
    [selected] = Extractors((adapter,)).candidates(media_type)
    request = ExtractionRequest(sys.stdin.buffer.read(), media_type)
    result = await run(selected, request, max_bytes=10_000, timeout=30)
    print(hashlib.sha256(encode(result)).hexdigest(), end="")

asyncio.run(main())
"""


def environment(seed: str) -> dict[str, str]:
    root = Path(__file__).resolve().parents[2]
    return {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(root / "src")}


@pytest.mark.parametrize("name", list(FIXTURES))
async def test_the_output_is_the_same_every_time(name: str) -> None:
    adapter, media_type = ADAPTERS[name]
    content = FIXTURES[name]
    first = await encoded(adapter(), content, media_type)
    assert await encoded(adapter(), content, media_type) == first
    digests = set()
    for seed in ("0", "1", "12345"):
        done = subprocess.run(
            [sys.executable, "-c", SCRIPT, name, media_type],
            input=content,
            capture_output=True,
            env=environment(seed),
            timeout=60,
            check=True,
        )
        digests.add(done.stdout.decode())
    assert digests == {hashlib.sha256(first).hexdigest()}
