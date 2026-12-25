"""The ``docling`` adapter through the guard (M07-5 criteria 1, 3 to 12).

All content is synthetic (``docling_inputs``). Every extraction runs the real child process,
except where a small script (``stubbed``) changes the child first.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.config import Settings
from brain.extraction import (
    Document,
    ExtractionFailure,
    ExtractionRequest,
    Extractors,
    adapters,
    anchor_text,
    encode,
    extraction_for,
    load_document,
    run,
)
from brain.extraction import docling_extractor as parent
from brain.extraction import docling_wire as wire
from brain.extraction.docling_extractor import DoclingExtractor
from brain.extraction.extract_job import EXTRACT_TIMEOUT, build_handler
from tests.extraction import docling_inputs as inputs
from tests.extraction.adapter_support import Row, Turns, lost, result_of, rows, texts
from tests.extraction.job_support import World, job

pytestmark = pytest.mark.anyio

TIKA = "http://tika:9998"


async def outcome_of(
    content: bytes, media_type: str, adapter: DoclingExtractor | None = None
) -> Document | ExtractionFailure:
    made = await result_of(adapter or DoclingExtractor(), content, media_type, timeout=120)
    return made.outcome


async def document_of(content: bytes, media_type: str) -> Document:
    outcome = await outcome_of(content, media_type)
    assert type(outcome) is Document, outcome
    return outcome


async def reason_of(
    content: bytes, media_type: str, adapter: DoclingExtractor | None = None
) -> str:
    outcome = await outcome_of(content, media_type, adapter)
    assert type(outcome) is ExtractionFailure, outcome
    return outcome.reason


def stubbed(tmp_path: Path, body: str, *arguments: str) -> DoclingExtractor:
    """An adapter whose child runs ``body`` (with ``child`` the module) and then answers."""
    script = tmp_path / "stub_child.py"
    script.write_text(
        "import sys\n"
        "from brain.extraction import docling_blocks_calc as blocks\n"
        "from brain.extraction import docling_child as child\n"
        "from brain.extraction import docling_wire as wire\n"
        f"{body}\n"
        "child.main(sys.argv[-1:])\n",
        encoding="utf-8",
    )
    flags = parent.CHILD_COMMAND[:-2]  # the adapter's interpreter and flags, without the module
    return DoclingExtractor((*flags, str(script), *arguments))


def says(expression: str) -> str:
    """A stub child that answers one element holding the JSON of ``expression``."""
    return (
        "import json, os, resource, socket\n"
        "def answer(essence, content):\n"
        f"    text = json.dumps({expression})\n"
        "    return wire.encode_document('lines', "
        "[blocks.Block('text', 'lines=1', None, None, text)], [])\n"
        "child._answer = answer"
    )


async def reported(adapter: DoclingExtractor) -> Any:
    outcome = await outcome_of(b"x", wire.DOCX, adapter)
    assert type(outcome) is Document, outcome
    return json.loads(outcome.elements[0].text)


@contextlib.contextmanager
def listener() -> Iterator[tuple[socket.socket, int]]:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.setblocking(False)
        yield server, server.getsockname()[1]


def unvisited(server: socket.socket) -> None:
    with pytest.raises(BlockingIOError):
        server.accept()


def test_docling_follows_the_line_adapters_and_precedes_tika() -> None:
    plain = adapters.production_extractors(Settings())
    with_tika = adapters.production_extractors(Settings(tika_endpoint=TIKA))
    for media_type in (wire.DOCX, wire.PPTX, wire.XLSX):
        [only] = plain.candidates(media_type)
        assert (only.name, only.family, only.version) == ("docling", "office", wire.VERSION)
        assert only.media_types == {wire.DOCX, wire.PPTX, wire.XLSX}
    for media_type in (wire.DOCX, wire.PPTX):
        assert [i.name for i in with_tika.candidates(media_type)] == ["docling", "tika"]
    assert [i.name for i in with_tika.candidates(wire.XLSX)] == ["docling"]
    for media_type in ("text/plain", "application/vnd.ms-excel.sheet.macroenabled.12"):
        assert "docling" not in [i.name for i in with_tika.candidates(media_type)]


async def test_word_gives_sections_and_tables_and_no_header_or_footer() -> None:
    document = await document_of(inputs.word(), wire.DOCX)

    assert document.layout == "sections"
    expected: list[Row] = [
        ("text", "section=0", None, None, "Preamble words."),
        ("heading", "section=1", 1, (1,), "First"),
        ("heading", "section=1.1", 2, (1, 1), "Inner"),
        ("text", "section=1.1", None, (1, 1), "Hello world, under"),
        ("text", "section=1.1", None, (1, 1), "item one"),
        ("text", "section=1.1", None, (1, 1), "item two"),
        ("table", "section=1.1", None, (1, 1), ""),
        ("heading", "section=2", 1, (2,), "Second"),
        ("text", "section=2", None, (2,), "Last words."),
    ]
    assert rows(document) == expected
    assert document.elements[6].rows == (("c00", "c01"), ("c10", "c11"))
    assert document.keys()[:3] == ("section=0#1", "section=1#1", "section=1.1#1")
    assert document.keys()[6] == "section=1.1#5"
    assert HEADERS.isdisjoint(" ".join(texts(document)).split())
    assert lost(document) == []


HEADERS = {inputs.HEADER_CANARY, inputs.FOOTER_CANARY}


async def test_slides_are_numbered_by_the_slide_list_with_their_notes() -> None:
    document = await document_of(inputs.slides(), wire.PPTX)

    assert document.layout == "slides"
    assert [(r[0], r[1], r[4]) for r in rows(document)] == [
        ("heading", "slide=1", "Title 1"),
        ("text", "slide=1", "Body 1"),
        ("notes", "slide=1/notes", "Say 1"),
        ("heading", "slide=2", "Title 2"),
        ("text", "slide=2", "Body 2"),
        ("heading", "slide=3", "Title 3"),
        ("text", "slide=3", "Body 3"),
        ("table", "slide=3", ""),
        ("notes", "slide=3/notes", "Say 3"),
    ]
    assert document.elements[7].rows == (("x", ""), ("", "y"))


async def test_sheets_give_the_cell_range_and_the_cached_values() -> None:
    document = await document_of(inputs.example_workbook(), wire.XLSX)

    assert document.layout == "sheets"
    assert [anchor_text(e.anchor) for e in document.elements] == [
        "sheet=Data!C5:E9",
        "sheet=Tv%C3%A5%20ark!A1:B2",
        "sheet=Secret!B2:C2",
    ]
    assert document.elements[0].rows == (
        ("name", "count", "double"),
        *((f"item {n}", str(n), str(n * 2)) for n in range(6, 10)),
    )
    assert document.elements[1].rows == (("a", "b"), ("c", "d"))
    assert document.elements[2].rows == (("hidden value", "x"),)


async def test_a_sheet_past_the_anchor_limits_is_a_part_failure() -> None:
    far: dict[tuple[int, int], object] = {(1_048_577, 1): "past the last row"}
    content = inputs.workbook([("Data", {(1, 1): "a"}, False), ("Far", far, False)])
    document = await document_of(content, wire.XLSX)

    assert [anchor_text(e.anchor) for e in document.elements] == ["sheet=Data!A1"]
    assert lost(document) == [("sheet=Far!A1", "unsupported")]


async def test_an_encrypted_package_starts_no_child(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[object] = []
    real = asyncio.create_subprocess_exec

    async def counted(*arguments: str, **options: Any) -> Any:
        started.append(arguments)
        return await real(*arguments, **options)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", counted)
    content = bytes.fromhex("d0cf11e0a1b11ae1") + b"\x00" * 512
    for media_type in (wire.DOCX, wire.PPTX, wire.XLSX):
        assert await reason_of(content, media_type) == "encrypted"
    assert started == []
    await document_of(inputs.word(), wire.DOCX)
    assert len(started) == 1


async def test_a_truncated_document_is_corrupt() -> None:
    content = inputs.word()
    assert await reason_of(content[: len(content) // 2], wire.DOCX) == "corrupt"


@pytest.mark.parametrize("mebibytes", [90, 200])
async def test_a_decompression_bomb_is_too_large_and_the_worker_goes_on(
    mebibytes: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = inputs.bomb(mebibytes)
    assert len(content) < 2 * 1024 * 1024
    turns = Turns()
    async with turns.ticking():
        assert await reason_of(content, wire.DOCX) == "too_large"
    assert turns.count > 100  # the event loop stayed free
    await document_of(inputs.word(), wire.DOCX)


async def test_more_output_than_the_bound_is_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parent, "MAX_OUTPUT_BYTES", 200)
    assert await reason_of(inputs.word(), wire.DOCX) == "too_large"


async def test_a_child_over_its_memory_is_too_large(tmp_path: Path) -> None:
    body = "child._answer = lambda essence, content: bytes(2 * wire.DOCLING_MEMORY_BYTES)"
    assert await reason_of(b"x", wire.DOCX, stubbed(tmp_path, body)) == "too_large"


async def test_a_child_that_exits_wrongly_or_answers_wrongly_is_an_extractor_error(
    tmp_path: Path,
) -> None:
    for body in (
        "import os\nchild._answer = lambda e, c: os._exit(3)",
        "child._answer = lambda e, c: b'not json'",
        'child._answer = lambda e, c: b\'{"failure":"corrupt","failure":"corrupt"}\'',
    ):
        assert await reason_of(b"x", wire.DOCX, stubbed(tmp_path, body)) == "extractor_error"


async def test_a_child_past_the_time_out_is_killed_and_gone(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    body = (
        "import os, time\n"
        "with open(sys.argv[1], 'w') as noted:\n"
        "    noted.write(str(os.getpid()))\n"
        "child._answer = lambda essence, content: time.sleep(120)"
    )
    adapter = stubbed(tmp_path, body, str(pid_file))
    [selected] = Extractors((adapter,)).candidates(wire.DOCX)
    request = ExtractionRequest(b"x", wire.DOCX)

    started = time.monotonic()
    made = await run(selected, request, max_bytes=1, timeout=10)

    assert made.outcome == ExtractionFailure("timeout")
    assert time.monotonic() - started < 60
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


async def test_a_cancelled_extraction_leaves_no_child(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    body = (
        "import os, time\n"
        "with open(sys.argv[1], 'w') as noted:\n"
        "    noted.write(str(os.getpid()))\n"
        "child._answer = lambda essence, content: time.sleep(120)"
    )
    adapter = stubbed(tmp_path, body, str(pid_file))
    task = asyncio.ensure_future(outcome_of(b"x", wire.DOCX, adapter))
    async with asyncio.timeout(60):
        while not pid_file.exists() or not pid_file.read_text():
            await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


async def test_the_child_opens_no_connection(tmp_path: Path) -> None:
    with listener() as (server, port):
        body = says(f"[attempt(n) for n in range(4)] if (port := {port}) else []") + (
            "\ndef attempt(n):\n"
            f"    address = ('127.0.0.1', {port})\n"
            "    try:\n"
            "        if n == 0: socket.create_connection(address, 5)\n"
            "        if n == 1: socket.socket().connect(address)\n"
            "        if n == 2: return socket.socket().connect_ex(address)\n"
            "        if n == 3: socket.getaddrinfo(*address)\n"
            "    except OSError as error:\n"
            "        return str(error)\n"
            "    return 'connected'"
        )
        refused = "the extraction child opens no connection"
        assert await reported(stubbed(tmp_path, body)) == [refused] * 4
        unvisited(server)


async def test_the_child_has_only_its_fixed_environment_and_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_CANARY", "canary-value")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    limits = (
        "[resource.getrlimit(n)[0] for n in (resource.RLIMIT_AS, resource.RLIMIT_CPU, "
        "resource.RLIMIT_NOFILE, resource.RLIMIT_CORE, resource.RLIMIT_FSIZE)]"
    )
    score = "open('/proc/self/oom_score_adj').read()"
    seen = "import os, stat\npipe = stat.S_ISFIFO(os.fstat(1).st_mode)\n" + says(
        f"[dict(os.environ), {limits}, {score}, sys.flags.hash_randomization, pipe]"
    )
    environment, found, oom, randomized, pipe = await reported(stubbed(tmp_path, seen))
    assert pipe  # the answer goes down a pipe, which ``RLIMIT_FSIZE`` 0 does not stop

    assert environment == parent.CHILD_ENVIRONMENT
    assert found == [wire.DOCLING_MEMORY_BYTES, wire.CPU_SECONDS, wire.OPEN_FILES, 0, 0]
    assert oom == "1000\n"
    assert randomized == 0  # ``PYTHONHASHSEED=0`` is in effect
    assert wire.CPU_SECONDS > EXTRACT_TIMEOUT


@pytest.mark.parametrize(
    "body",
    [
        "from brain.extraction import docling_sandbox\n"
        "docling_sandbox.OOM_SCORE_PATH = '/proc/self/no_such_entry'",
        "import resource\n"
        "real = resource.setrlimit\n"
        "def limit(which, value):\n"
        "    if which == resource.RLIMIT_FSIZE:\n"
        "        raise ValueError('refused')\n"
        "    real(which, value)\n"
        "resource.setrlimit = limit",
    ],
    ids=["oom score", "file size"],
)
async def test_a_limit_that_cannot_be_set_ends_the_child(body: str, tmp_path: Path) -> None:
    """The stub would answer a document: the child must end before it parses anything."""
    adapter = stubbed(tmp_path, f"{body}\n{says('1')}")
    assert await reason_of(b"x", wire.DOCX, adapter) == "extractor_error"


def test_the_production_adapter_starts_the_child_command() -> None:
    [selected] = adapters.production_extractors(Settings()).candidates(wire.DOCX)
    assert type(selected.adapter) is DoclingExtractor
    assert selected.adapter._command == parent.CHILD_COMMAND


TEXT_PARTS = [(wire.DOCX, False), (wire.PPTX, False), (wire.XLSX, False), (wire.XLSX, True)]
PART_IDS = ["docx", "pptx", "xlsx inline", "xlsx shared"]


@pytest.mark.parametrize("external", [False, True], ids=["internal", "external"])
@pytest.mark.parametrize(("media_type", "shared"), TEXT_PARTS, ids=PART_IDS)
async def test_no_entity_is_expanded(
    media_type: str, shared: bool, external: bool, tmp_path: Path
) -> None:
    canary = "ENTITY-CANARY-7731"
    target = tmp_path / "canary"
    target.write_text(canary, encoding="utf-8")
    declared = f'SYSTEM "{target.as_uri()}"' if external else f'"{canary}"'
    content = inputs.with_entity(media_type, declared, shared=shared)
    made = await result_of(DoclingExtractor(), content, media_type, timeout=120)

    if type(made.outcome) is Document:
        assert canary.encode() not in encode(made)
    else:
        assert type(made.outcome) is ExtractionFailure
        assert made.outcome.reason in {"corrupt", "too_large"}


@pytest.mark.parametrize(("media_type", "shared"), TEXT_PARTS, ids=PART_IDS)
async def test_the_entity_packages_hold_the_text_they_replace(
    media_type: str, shared: bool
) -> None:
    """Without the declaration the same package gives the word, so the test above reads that
    part."""
    document = await document_of(inputs.with_entity(media_type, None, shared=shared), media_type)
    found = [e.text for e in document.elements] + [
        cell for e in document.elements for row in e.rows or () for cell in row
    ]
    assert any("PLAIN-WORD" in text for text in found)


@pytest.mark.parametrize(
    ("build", "media_type"),
    [
        (inputs.pictured_word, wire.DOCX),
        (inputs.pictured_slides, wire.PPTX),
        (inputs.pictured_workbook, wire.XLSX),
    ],
)
async def test_no_picture_is_decoded(build: Any, media_type: str, tmp_path: Path) -> None:
    """The text around a picture is extracted, and no image decoder is reached."""
    body = (
        "from PIL import ImageFile\n"
        "def decode(*arguments, **options):\n"
        "    raise SystemExit(9)\n"
        "ImageFile.ImageFile.__init__ = decode\n"
        "ImageFile.ImageFile.load = decode"
    )
    outcome = await outcome_of(build(), media_type, stubbed(tmp_path, body))

    assert type(outcome) is Document, outcome
    found = [e.text for e in outcome.elements] + [
        cell for e in outcome.elements for row in e.rows or () for cell in row
    ]
    assert "Before the picture." in found


async def test_a_time_out_ends_the_child_s_whole_process_group(tmp_path: Path) -> None:
    pid_file = tmp_path / "pids"
    body = (
        "import os, subprocess, time\n"
        "helper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "with open(sys.argv[1], 'w') as noted:\n"
        "    noted.write(f'{os.getpid()} {helper.pid}')\n"
        "child._answer = lambda essence, content: time.sleep(120)"
    )
    adapter = stubbed(tmp_path, body, str(pid_file))
    [selected] = Extractors((adapter,)).candidates(wire.DOCX)

    started = time.monotonic()
    made = await run(selected, ExtractionRequest(b"x", wire.DOCX), max_bytes=1, timeout=10)

    assert made.outcome == ExtractionFailure("timeout")
    assert time.monotonic() - started < 60
    child_pid, helper_pid = (int(pid) for pid in pid_file.read_text().split())
    async with asyncio.timeout(10):
        while not (ended(child_pid) and ended(helper_pid)):
            await asyncio.sleep(0.05)


def ended(pid: int) -> bool:
    """True if the process is gone, or dead and only waiting to be reaped."""
    try:
        status = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return True
    return status.rpartition(")")[2].split()[0] in ("Z", "X")


@pytest.mark.parametrize("build", [inputs.linked_word, inputs.linked_slides])
async def test_no_outside_reference_is_followed(build: Any) -> None:
    media_type = wire.DOCX if build is inputs.linked_word else wire.PPTX
    with listener() as (server, port):
        await document_of(build(f"http://127.0.0.1:{port}/picture.png"), media_type)
        unvisited(server)


async def test_the_bounds_leave_part_failures(tmp_path: Path) -> None:
    body = "blocks.MAX_ELEMENTS = 3\nblocks.MAX_ELEMENT_CHARS = 8"
    outcome = await outcome_of(inputs.word(), wire.DOCX, stubbed(tmp_path, body))

    assert type(outcome) is Document
    assert texts(outcome) == ["First", "Inner", "item one"]
    assert lost(outcome) == [
        ("section=0", "too_large"),  # the long preamble
        ("section=1.1", "too_large"),  # the long paragraph
        ("section=1.1", "too_large"),  # the rest, from "item two"
    ]


@pytest.mark.parametrize(
    ("build", "media_type"),
    [
        (inputs.word, wire.DOCX),
        (inputs.slides, wire.PPTX),
        (inputs.example_workbook, wire.XLSX),
    ],
)
async def test_the_same_bytes_give_the_same_encoding(
    build: Any, media_type: str, tmp_path: Path
) -> None:
    source = tmp_path / "input"
    source.write_bytes(build())
    script = tmp_path / "extract.py"
    script.write_text(
        "import asyncio, sys\n"
        "from brain.extraction import ExtractionRequest, Extractors, encode, run\n"
        "from brain.extraction.docling_extractor import DoclingExtractor\n"
        "async def main():\n"
        "    content = open(sys.argv[1], 'rb').read()\n"
        "    [one] = Extractors((DoclingExtractor(),)).candidates(sys.argv[2])\n"
        "    request = ExtractionRequest(content, sys.argv[2])\n"
        "    made = await run(one, request, max_bytes=len(content), timeout=120)\n"
        "    sys.stdout.buffer.write(encode(made))\n"
        "asyncio.run(main())\n",
        encoding="utf-8",
    )
    found = {
        subprocess.run(
            [sys.executable, str(script), str(source), media_type],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            check=True,
        ).stdout
        for seed in ("1", "2", "3")
    }
    content = source.read_bytes()
    for _ in range(2):
        found.add(encode(await result_of(DoclingExtractor(), content, media_type)))
    assert len(found) == 1
    assert b'"elements"' in found.pop()


class CountedCells(dict[tuple[int, int], object]):
    """Cells that count how often they are gone through, or taken to be sorted."""

    passes = 0

    def __iter__(self) -> Iterator[tuple[int, int]]:
        self.passes += 1
        return super().__iter__()

    def keys(self) -> Any:
        self.passes += 1
        return super().keys()

    def values(self) -> Any:
        self.passes += 1
        return super().values()

    def items(self) -> Any:
        self.passes += 1
        return super().items()


def test_a_test_workbook_goes_through_its_cells_as_often_for_many_rows_as_for_few() -> None:
    def passes(rows: int) -> int:
        where = ((row, column) for row in range(1, rows + 1) for column in (1, 2))
        cells = CountedCells(dict.fromkeys(where, 1))
        inputs.workbook([("Data", cells, False)])
        return cells.passes

    few = passes(3)
    assert few > 0
    assert passes(300) == few


@pytest.mark.parametrize(
    ("build", "media_type", "count"),
    [
        (lambda: inputs.large_slides(200), wire.PPTX, 600),
        (lambda: inputs.large_word(200), wire.DOCX, 1800),
        (lambda: inputs.large_workbook(10_000, 10), wire.XLSX, 1),
    ],
    ids=["200 slides", "200 pages", "100000 cells"],
)
async def test_large_inputs_finish_in_time(build: Any, media_type: str, count: int) -> None:
    content = build()
    started = time.monotonic()
    document = await document_of(content, media_type)
    assert time.monotonic() - started < 60
    assert len(document.elements) >= count
    assert lost(document) == []


async def test_the_extract_job_stores_what_the_adapter_gives(world: World) -> None:
    source = await world.source()
    contents = {
        wire.DOCX: inputs.word(),
        wire.PPTX: inputs.slides(),
        wire.XLSX: inputs.example_workbook(),
    }
    added = {
        media_type: await world.add(source, name, content, media_type=media_type)
        for name, (media_type, content) in zip("abc", contents.items(), strict=True)
    }
    handler = build_handler(world.env, adapters.production_extractors(world.settings))
    await handler(job(source))

    links = await world.links()
    for media_type, (_, revision_id) in added.items():
        outcome, reason, selection = links[revision_id]
        assert (outcome, reason) == ("extracted", None)
        assert selection.startswith(f"docling@{wire.VERSION};")
        async with world.connect() as conn:
            record = await extraction_for(conn, revision_id)
        assert record is not None
        stored = await load_document(world.store, record)
        expected = await document_of(contents[media_type], media_type)
        assert stored == expected
