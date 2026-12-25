"""The two bounds of ``read`` (M10-14): what is read at each, what is not over it, and what reads at
the bounds cost the process. Real PostgreSQL and the real route; synthetic data only. The numbers in
the docstrings are the acceptance criteria of ``docs/work/M10-14.md``. The bounds stand here as
numbers, so that a constant that is changed alone is red whatever it costs.

No result here has parts (M10-15): a set is made for each over 1 MiB, and :func:`stored` takes it
away, as it is before the first run of a source after an upgrade. So what is over 1 MiB is read
whole, which is what these bounds are for.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.api.read_store import MAX_RESULT_BYTES, MAX_SOURCE_BYTES
from brain.extraction import Document, Element, LineAnchor, decode, encode, excerpts
from brain.extraction.document_policy import essence_of
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.result import ExtractionFailure, ExtractionResult
from tests.api.item_support import FAKE, PLAIN, Item, ItemWorld, item_world
from tests.api.read_blobs import WIDE, dearest_result, dearest_text
from tests.api.read_support import NOT_FOUND_BODY
from tests.extraction.adapter_support import Turns
from tests.extraction.job_support import Adapter

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).parents[2]
HTML = "text/html"
MARKDOWN = "text/markdown"
WORKBOOK = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
LIMIT = 100_000  # characters, the most that one read gives
MIB = 1024 * 1024
RESULT = 2 * MIB
SOURCE = 1 * MIB
BETWEEN = 3 * MIB // 2  # over the bound of a source text, under the one of a result
SMALL = 1000


class Given(Adapter):
    """Finds the document it was given for each content."""

    def __init__(self, documents: dict[bytes, Document]) -> None:
        super().__init__(essences=(FAKE, HTML, WORKBOOK))
        self.documents = documents

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        return self.documents[request.content]


def result_size(document: Document) -> int:
    return len(encode(ExtractionResult("0" * 64, FAKE, "fake", "1", document)))


def text_document(size: int) -> Document:
    """A document whose stored result, as :class:`Given` makes it, has exactly ``size`` bytes. No
    two places of its text are alike, and its first and last characters are not ASCII."""

    def of(texts: list[str]) -> Document:
        lines = (Element("text", LineAnchor(n, n), None, t) for n, t in enumerate(texts, 1))
        return Document("lines", tuple(lines))

    texts = [WIDE, "\u00e9"]
    each = result_size(of([*texts, "word " * 80])) - result_size(of(texts)) + 20
    count = (size - result_size(of(texts))) // each
    texts[1:1] = [f"{n} " + "word " * 80 for n in range(count)]
    texts[1] += "x" * (size - result_size(of(texts)))
    return of(texts)


def source_text(size: int) -> bytes:
    """The same for a source text: lines that differ, of exactly ``size`` bytes."""
    lines = "".join(f"{n} some words\n" for n in range(size // 14)).encode()
    first, last = f"{WIDE}\n".encode(), "\n\u00e9".encode()
    text = first + lines[: size - len(first) - len(last)]
    return text + b"x" * (size - len(text) - len(last)) + last


@pytest.fixture
async def w(db_url: str) -> AsyncIterator[ItemWorld]:
    async with item_world(db_url) as made:
        yield made


async def stored(
    w: ItemWorld, content: bytes, media_type: str, document: Document | None = None
) -> Item:
    item = await w.item(uuid4().hex, content, media_type)
    if document is not None:
        await w.extract(None, Given({content: document}))
        [(size,)] = await w.extraction.rows(
            "SELECT c.size FROM revision_extractions l JOIN extractions e "
            "ON e.id = l.extraction_id JOIN content_objects c ON c.content_hash = e.result_hash "
            "WHERE l.revision_id = %s",
            item.revision_id,
        )
        assert size == result_size(document) - len(FAKE) + len(essence_of(media_type) or "")
        await w.execute("DELETE FROM extraction_parts")
    return item


async def refused(w: ItemWorld, item: Item, **params: str) -> None:
    """``too_large`` with the citation, and the store is not asked."""
    w.store.gets.clear()
    body = await w.body(item, **params)
    assert body["status"] == "too_large"
    (result,) = body["results"]
    assert result["citation"]["revision"] == item.revision
    assert result["citation"]["link"] is not None
    assert w.store.gets == []


# ---- 2: at each bound, and one byte over ---------------------------------------------------------


async def test_a_result_of_the_bound_is_read_whole_and_one_byte_more_is_not(w: ItemWorld) -> None:
    document = text_document(RESULT)
    assert result_size(document) == RESULT
    item = await stored(w, b"at the bound", FAKE, document)

    pieces = await w.pieces(item, LIMIT)

    assert len(pieces) > 2
    assert "".join(pieces) == "\n\n".join(element.text for element in document.elements)
    over = await stored(w, b"over it", FAKE, text_document(RESULT + 1))
    await refused(w, over)


@pytest.mark.parametrize("params", [{}, {"range": "lines=2-9000000"}], ids=["whole", "lines"])
async def test_a_source_of_the_bound_is_read_whole_and_one_byte_more_is_not(
    w: ItemWorld, params: dict[str, str]
) -> None:
    content = source_text(SOURCE)
    assert len(content) == SOURCE
    item = await stored(w, content, PLAIN)

    pieces = await w.pieces(item, LIMIT, **params)

    assert len(pieces) > 2
    text = content.decode()
    assert "".join(pieces) == (text.split("\n", 1)[1] if params else text)
    await refused(w, await stored(w, content + b"x", PLAIN), **params)


# ---- 3: which bound applies ----------------------------------------------------------------------

LINES = {"range": "lines=1-2"}
WHICH: dict[str, tuple[str, int, int, dict[str, str], str]] = {
    # media type, bytes of the source, bytes of the result, range, status
    "lines of a page": (HTML, SOURCE, RESULT + 1, LINES, "ok"),
    "lines of a page over it": (HTML, BETWEEN, SMALL, LINES, "too_large"),
    "a whole page": (HTML, BETWEEN, BETWEEN, {}, "ok"),
    "a whole page over it": (HTML, SMALL, RESULT + 1, {}, "too_large"),
    "a whole Markdown file": (MARKDOWN, SOURCE, 0, {}, "ok"),
    "a whole Markdown file over it": (MARKDOWN, BETWEEN, 0, {}, "too_large"),
    "a workbook": (WORKBOOK, 5 * MIB, BETWEEN, {}, "ok"),
    "a workbook over it": (WORKBOOK, SMALL, RESULT + 1, {}, "too_large"),
}


@pytest.mark.parametrize(
    ("media_type", "source", "result", "params", "status"), WHICH.values(), ids=WHICH
)
async def test_which_bound_applies(
    w: ItemWorld, media_type: str, source: int, result: int, params: dict[str, str], status: str
) -> None:
    """2, 3: 1.5 MiB of a result are read, and 1.5 MiB of a source text are not."""
    document = None
    if result:
        longer = len(media_type) - len(FAKE)  # the media type stands in the result
        document = text_document(result - longer)
    item = await stored(w, source_text(source), media_type, document)
    if status == "ok":
        assert (await w.body(item, **params))["status"] == "ok"
    else:
        await refused(w, item, **params)


async def test_an_item_out_of_sight_is_one_404_whatever_its_size(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6: and the ledger is not asked for a size."""
    small = await stored(w, b"small", PLAIN)
    text = await stored(w, source_text(BETWEEN), PLAIN)
    result = await stored(w, b"large", FAKE, text_document(RESULT + 1))
    await refused(w, text)
    await refused(w, result)
    asked: list[str] = []
    for name in ("source_for", "any_extraction_for", "blob_size"):
        real = getattr(excerpts, name)

        def noted(*args: Any, name: str = name, real: Any = real) -> Any:
            asked.append(name)
            return real(*args)

        monkeypatch.setattr(excerpts, name, noted)

    answers = [
        await w.get(asset, "eve") for asset in (small.asset, text.asset, result.asset, uuid4())
    ]

    assert [(a.status_code, a.content) for a in answers] == [(404, NOT_FOUND_BODY)] * 4
    assert asked == []
    await refused(w, result)
    assert asked == ["source_for", "any_extraction_for", "blob_size"]


# ---- 4: the memory -------------------------------------------------------------------------------

# MiB over the idle process. Measured: 75 to 80 for both, 70 for the document, 11 for the text. The
# limits are a quarter over that, and 5 MiB over it for the text. The 96 here is a quarter over the
# first figure, 77, not the 96 by which the work file chooses a bound: that one is for the whole
# process in the image.
PAIR, ALONE, TEXT = 96, 88, 16


@pytest.mark.parametrize(
    ("names", "limit"),
    [(["result", "text"], PAIR), (["result"], ALONE), (["text"], TEXT)],
    ids=["both", "result", "text"],
)
def test_reads_at_the_bounds_stay_in_the_memory_budget(
    tmp_path: Path, names: list[str], limit: int
) -> None:
    """4: ten rounds of the dearest blobs, in a process of their own. The blobs grow with the
    constants, so a constant that is raised is red here."""
    blobs = {"result": dearest_result(MAX_RESULT_BYTES), "text": dearest_text(MAX_SOURCE_BYTES)}
    assert [len(blob) for blob in blobs.values()] == [MAX_RESULT_BYTES, MAX_SOURCE_BYTES]
    decode(blobs["result"])
    for name in names:
        (tmp_path / name).write_bytes(blobs[name])

    done = subprocess.run(
        [sys.executable, "-m", "tests.api.read_memory", "10", *names],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert done.returncode == 0, done.stderr
    assert float(done.stdout) <= limit


# ---- 5: the event loop ---------------------------------------------------------------------------


class Working:
    """The real work of the decode thread, counted: how many pieces began, how many ran at once, the
    turns that the event loop took while each ran, and which of them ran in the loop's thread."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, turns: Turns) -> None:
        self.turns = turns
        self.started = self.inside = self.peak = 0
        self.taken: dict[str, int] = {}
        self.loop, self.in_loop = threading.get_ident(), list[str]()
        for name in ("_stored_excerpt", "_source_excerpt"):
            monkeypatch.setattr(excerpts, name, self.counted(name, getattr(excerpts, name)))

    def counted(self, name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def work(*args: Any, **kwargs: Any) -> Any:
            self.started += 1
            self.inside += 1
            self.peak = max(self.peak, self.inside)
            if threading.get_ident() == self.loop:
                self.in_loop.append(name)
            before = self.turns.count
            try:
                return real(*args, **kwargs)
            finally:
                self.taken[name] = self.turns.count - before
                self.inside -= 1

        return work


async def test_the_loop_stays_free_while_reads_at_the_bounds_are_worked_on(
    w: ItemWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5: and a run cancelled during it keeps the turn, and the next one answers."""
    result = await stored(w, b"result", FAKE, decoded(dearest_result(MAX_RESULT_BYTES - 100)))
    text = await stored(w, dearest_text(MAX_SOURCE_BYTES), PLAIN)
    turns = Turns()
    working = Working(monkeypatch, turns)
    async with turns.ticking():
        gone = asyncio.create_task(w.get(result.asset))
        async with asyncio.timeout(60):
            while not working.inside:
                await asyncio.sleep(0)
        gone.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gone
        assert (working.inside, w.factory.open) == (1, 0)
        after = await w.body(text, range="lines=2-9000000")
        assert after["status"] == "ok"
        assert (working.started, working.peak) == (2, 1)
    assert working.taken["_stored_excerpt"] >= 20
    # The cut of a text at its bound takes a few milliseconds, too few to count turns in.
    assert set(working.taken) == {"_stored_excerpt", "_source_excerpt"}
    assert working.in_loop == []


def decoded(result: bytes) -> Document:
    outcome = decode(result).outcome
    assert isinstance(outcome, Document)
    return outcome
