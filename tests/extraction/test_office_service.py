"""The service for Office files and its client (M07-16 criteria 1, 4, 5 and 7).

Every extraction runs the real child. What ends a child's leftovers is shown in a container
(``test_office_container``). All content is synthetic (``docling_inputs``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from brain.config import Settings
from brain.extraction import (
    Document,
    ExtractionFailure,
    ExtractionResult,
    adapters,
    encode,
    office_client,
    office_service,
)
from brain.extraction import docling_extractor as parent
from brain.extraction import docling_wire as wire
from brain.extraction.errors import ExtractorUnavailable
from brain.extraction.extractor import Extractor
from brain.extraction.office_client import OfficeServiceExtractor
from tests.extraction import docling_inputs as inputs
from tests.extraction.adapter_support import result_of
from tests.extraction.child_adapter import DoclingExtractor
from tests.extraction.office_support import (
    Sweep,
    answers,
    closed_port,
    raw_server,
    request_head,
    says,
    service,
)

pytestmark = pytest.mark.anyio

CANARY = "CANARY-7f3a"


async def made(
    adapter: Extractor, content: bytes, media_type: str, **options: Any
) -> ExtractionResult:
    return await result_of(adapter, content, media_type, **{"timeout": 120, **options})


async def reason(adapter: Extractor, content: bytes = b"PK-x", media_type: str = wire.DOCX) -> str:
    outcome = (await made(adapter, content, media_type)).outcome
    assert type(outcome) is ExtractionFailure, outcome
    return outcome.reason


def stub(tmp_path: Path, body: str) -> tuple[str, ...]:
    """A child command that runs ``body`` (with ``child`` the module) before it answers."""
    script = tmp_path / "stub_child.py"
    script.write_text(
        "import os, sys, time\n"
        "from brain.extraction import docling_child as child\n"
        f"{body}\n"
        "child.main(sys.argv[-1:])\n",
        encoding="utf-8",
    )
    return (*parent.CHILD_COMMAND[:-2], str(script))


def pid_file_stub(tmp_path: Path, then: str = "time.sleep(60)") -> tuple[tuple[str, ...], Path]:
    pid = tmp_path / "pid"
    return stub(
        tmp_path,
        "def answer(essence, content):\n"
        f"    open({str(pid)!r} + '.new', 'w').write(str(os.getpid()))\n"
        f"    os.rename({str(pid)!r} + '.new', {str(pid)!r})\n"
        f"    {then}\n"
        "child._answer = answer\n"
        # The pid file is the stub's one write; the limit on file sizes would stop it.
        "child.confine = lambda: None",
    ), pid


async def until(happened: Callable[[], bool]) -> None:
    async with asyncio.timeout(60):
        while not happened():
            await asyncio.sleep(0.01)


def gone(pid: Path) -> bool:
    try:
        os.kill(int(pid.read_text()), 0)
    except ProcessLookupError:
        return True
    return False


async def post(base: str, content: Any, media_type: str = wire.DOCX) -> httpx.Response:
    async with httpx.AsyncClient(trust_env=False, timeout=120) as client:
        return await client.post(
            base + wire.EXTRACT_PATH, content=content, headers={"Content-Type": media_type}
        )


def truncated() -> bytes:
    content = inputs.word()
    return content[: len(content) // 2]


FIXTURES: dict[str, tuple[str, Callable[[], bytes]]] = {
    "word": (wire.DOCX, inputs.word),
    "word, a preamble and 20 pages": (wire.DOCX, lambda: inputs.large_word(20)),
    "word, a picture": (wire.DOCX, inputs.pictured_word),
    "word, merged cells": (wire.DOCX, lambda: inputs.merged_word(2, 5, 3)),
    "slides": (wire.PPTX, inputs.slides),
    "slides, a picture": (wire.PPTX, inputs.pictured_slides),
    "slides, ragged tables": (wire.PPTX, lambda: inputs.ragged_slides(2, 3, 3)),
    "workbook": (wire.XLSX, inputs.example_workbook),
    "workbook, a picture": (wire.XLSX, inputs.pictured_workbook),
    "word, truncated": (wire.DOCX, truncated),
    "word, a bomb": (wire.DOCX, lambda: inputs.bomb(600)),
    "word, encrypted": (wire.DOCX, lambda: bytes.fromhex("d0cf11e0a1b11ae1") + b"x" * 512),
    "word, not a package": (wire.DOCX, lambda: b"PK-nothing"),
    "slides, an entity": (wire.PPTX, lambda: inputs.with_entity(wire.PPTX, "expanded")),
    "workbook, an entity": (wire.XLSX, lambda: inputs.with_entity(wire.XLSX, "expanded")),
}


@pytest.mark.parametrize("name", FIXTURES)
async def test_the_service_gives_the_same_stored_document_as_the_child(name: str) -> None:
    media_type, build = FIXTURES[name]
    content = build()
    sweep = Sweep()
    async with service(sweep) as base:
        through_service, through_child = await asyncio.gather(  # side by side: two children
            made(OfficeServiceExtractor(base), content, media_type),
            made(DoclingExtractor(), content, media_type),
        )

    assert encode(through_service) == encode(through_child)
    assert sweep.ended == 0


async def test_the_fixtures_hold_documents_and_failures() -> None:
    """The control for the comparison above: it compares something of both kinds."""
    async with service() as base:
        client = OfficeServiceExtractor(base)
        assert type((await made(client, inputs.word(), wire.DOCX)).outcome) is Document
        assert await reason(client, truncated()) == "corrupt"


def test_the_client_is_the_docling_adapter_by_name_and_version() -> None:
    client = OfficeServiceExtractor("http://office:8000")
    child = DoclingExtractor()
    assert (client.name, client.version, client.family, client.media_types) == (
        child.name,
        child.version,
        child.family,
        child.media_types,
    )
    assert "office" not in repr(client)


def test_the_setting_chooses_the_client_and_unset_warns_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unset is a missing extractor (M07-17): nothing takes an Office file in the worker."""
    with caplog.at_level(logging.WARNING, logger=adapters.__name__):
        chosen = adapters.production_extractors(
            Settings(office_extractor_endpoint="http://o:1")
        ).candidates(wire.XLSX)
        assert [type(only.adapter) for only in chosen] == [OfficeServiceExtractor]
        assert caplog.records == []
        unset = adapters.production_extractors(Settings())
        assert [unset.candidates(essence) for essence in wire.MEDIA_TYPES] == [(), (), ()]
    assert [r.getMessage() for r in caplog.records] == [
        "office files are not read: office_extractor_endpoint is not set"
    ]


def test_the_warning_says_what_tika_still_reads(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=adapters.__name__):
        chosen = adapters.production_extractors(Settings(tika_endpoint="http://t:1"))
    read = {essence: bool(chosen.candidates(essence)) for essence in wire.MEDIA_TYPES}
    assert read == {wire.DOCX: True, wire.PPTX: True, wire.XLSX: False}
    assert [r.getMessage() for r in caplog.records] == [
        "office_extractor_endpoint is not set: docx and pptx go to Tika, xlsx is not read"
    ]


# --- bounds (criterion 4) -------------------------------------------------------------------


@pytest.mark.parametrize("chunked", [False, True])
async def test_a_body_over_the_limit_is_refused(tmp_path: Path, chunked: bool) -> None:
    async def pieces() -> AsyncIterator[bytes]:
        for _ in range(5):
            yield b"x" * 1024

    sweep = Sweep()
    async with service(sweep, max_body=4096) as base:
        response = await post(base, pieces() if chunked else b"x" * 4097)
        assert response.status_code == 413
        # Declared too large: no child was started. Too large as it came: its child is ended.
        assert sweep.calls == (1 if chunked else 0)
        assert await reason(OfficeServiceExtractor(base), b"x" * 4097) == "too_large"


async def test_a_body_at_the_limit_is_taken() -> None:
    async with service(max_body=4096) as base:
        response = await post(base, b"x" * 4096)
    assert (response.status_code, response.json()) == (200, {"failure": "corrupt"})


async def test_the_413_comes_before_the_body_is_read() -> None:
    async with service(max_body=10) as base:
        reader, writer = await asyncio.open_connection("127.0.0.1", int(base.rsplit(":", 1)[1]))
        writer.write(
            b"POST /extract HTTP/1.1\r\nHost: x\r\nContent-Length: 11\r\n"
            + f"Content-Type: {wire.DOCX}\r\n\r\n".encode()
        )
        async with asyncio.timeout(10):
            status = await reader.readline()
        writer.close()
    assert b" 413 " in status


async def test_a_file_over_the_services_limit_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wire, "MAX_BODY_BYTES", 8)
    assert await reason(OfficeServiceExtractor(closed_port()), b"x" * 9) == "too_large"


async def test_a_body_that_comes_too_slowly_is_given_up(tmp_path: Path) -> None:
    sweep = Sweep()
    command, pid = pid_file_stub(tmp_path)
    async with service(sweep, command=command, body_seconds=1.0) as base:
        reader, writer = await asyncio.open_connection("127.0.0.1", int(base.rsplit(":", 1)[1]))
        writer.write(
            b"POST /extract HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n"
            + f"Content-Type: {wire.DOCX}\r\n\r\nPK".encode()
        )
        async with asyncio.timeout(30):
            status = await reader.readline()
        writer.close()
    assert b" 408 " in status
    assert (sweep.calls, pid.exists()) == (1, False)


async def test_a_second_file_waits_and_is_then_refused(tmp_path: Path) -> None:
    command, pid = pid_file_stub(tmp_path)
    async with service(command=command, wait_seconds=0.2) as base:
        first = asyncio.ensure_future(post(base, b"x"))
        await until(pid.exists)
        assert (await post(base, b"x")).status_code == 503
        async with httpx.AsyncClient(trust_env=False) as client:
            assert (await client.get(base + wire.HEALTH_PATH)).status_code == 200
        with pytest.raises(ExtractorUnavailable):
            await made(OfficeServiceExtractor(base), b"x", wire.DOCX)
        first.cancel()
        await until(lambda: gone(pid))


async def test_a_second_file_that_need_not_wait_long_is_read() -> None:
    async with service() as base:
        both = await asyncio.gather(post(base, inputs.word()), post(base, inputs.word()))
    assert [response.status_code for response in both] == [200, 200]


async def test_an_answer_over_the_limit_is_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    async with service() as base:
        monkeypatch.setattr(parent, "MAX_OUTPUT_BYTES", 10)
        response = await post(base, inputs.word())
        assert (response.status_code, response.json()) == (200, {"failure": "too_large"})


async def test_the_client_reads_an_answer_only_up_to_its_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = wire.encode_document("lines", [], [])
    async with raw_server(says(answers("200 OK", body))) as base:
        client = OfficeServiceExtractor(base)
        assert type((await made(client, b"x", wire.DOCX)).outcome) is Document
        monkeypatch.setattr(office_client, "MAX_ANSWER_BYTES", len(body) - 1)
        assert await reason(client) == "too_large"


async def test_a_child_over_its_memory_is_too_large(tmp_path: Path) -> None:
    command = stub(tmp_path, "child._convert = lambda essence, content: bytearray(1 << 40)")
    async with service(command=command) as base:
        assert await reason(OfficeServiceExtractor(base)) == "too_large"


@pytest.mark.parametrize("body", ["time.sleep(60)", "os.close(1); time.sleep(60)", "os._exit(3)"])
async def test_a_child_over_its_time_or_ending_without_an_answer_is_a_failure_of_the_file(
    tmp_path: Path, body: str
) -> None:
    sweep = Sweep()
    command = stub(tmp_path, f"def answer(e, c):\n    {body}\nchild._answer = answer")
    seconds = 60.0 if "_exit" in body else 1.0
    async with service(sweep, command=command, run_seconds=seconds) as base:
        assert (await post(base, b"x")).status_code == wire.CHILD_FAILED_STATUS
        assert await reason(OfficeServiceExtractor(base)) == "extractor_error"
    assert (sweep.calls, sweep.ended) == (2, 0)


@pytest.mark.parametrize("while_reading", [True, False])
async def test_a_client_that_leaves_has_its_child_killed(
    tmp_path: Path, while_reading: bool
) -> None:
    command, pid = pid_file_stub(tmp_path)
    sweep = Sweep()
    async with service(sweep, command=command) as base:
        _, writer = await asyncio.open_connection("127.0.0.1", int(base.rsplit(":", 1)[1]))
        length = 100 if while_reading else 2
        writer.write(
            f"POST /extract HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n"
            f"Content-Type: {wire.DOCX}\r\n\r\nPK".encode()
        )
        if not while_reading:
            await until(pid.exists)
        else:
            await asyncio.sleep(0.5)
        writer.close()
        await until(lambda: sweep.calls == 1)
    assert while_reading or gone(pid)


async def test_what_cannot_be_ended_ends_the_service() -> None:
    sweep = Sweep()
    sweep.left = True
    async with service(sweep) as base:
        await post(base, inputs.word())
    assert (sweep.calls, sweep.ended) == (1, 1)


async def test_only_the_two_routes_and_the_three_types_are_served() -> None:
    sweep = Sweep()
    async with service(sweep) as base, httpx.AsyncClient(trust_env=False) as client:
        assert (await client.get(base + "/extract")).status_code == 404
        assert (await client.get(base + "/")).status_code == 404
        assert (await client.post(base + "/healthz")).status_code == 404
        assert (await post(base, b"x", "text/plain")).status_code == 415
    assert sweep.calls == 0


# --- the worker trusts nothing of the answer (criterion 5) ----------------------------------


def element(**changes: Any) -> bytes:
    found = {"kind": "text", "anchor": "lines=1", "section": None, "level": None}
    found |= {"text": "x", "rows": None} | changes
    return json.dumps({"layout": "lines", "elements": [found], "failures": []}).encode()


BAD_ANSWERS = {
    "not JSON": b"<html>",
    "another form": b'{"document": 1}',
    "a duplicate key": b'{"failure": "corrupt", "failure": "corrupt"}',
    "a reason that is none": b'{"failure": "timeout"}',
    "a place that does not exist": element(anchor="lines=0"),
    "a place of another layout": element(anchor="slide=1"),
    "not ASCII": "{\u00e4".encode(),
    "nothing": b"",
}


@pytest.mark.parametrize("name", BAD_ANSWERS)
async def test_an_answer_not_in_the_form_is_a_failure_of_the_file(name: str) -> None:
    async with raw_server(says(answers("200 OK", BAD_ANSWERS[name]))) as base:
        found = await reason(OfficeServiceExtractor(base))
    assert found in ("extractor_error", "invalid_output")


@pytest.mark.parametrize(
    "reply",
    [
        answers("200 OK", b'{"failure": "cor', length=100),
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n{\r\n",
        answers("200 OK", element(), extra="Content-Encoding: gzip\r\n"),
    ],
    ids=["cut off", "a chunk cut off", "encoded"],
)
async def test_an_answer_cut_off_or_encoded_is_a_failure_of_the_file(reply: bytes) -> None:
    async with raw_server(says(reply)) as base:
        assert await reason(OfficeServiceExtractor(base)) == "extractor_error"


async def test_a_redirect_is_not_followed() -> None:
    seen: list[bytes] = []
    async with raw_server(says(answers("200 OK", element()), seen)) as elsewhere:
        moved = answers("307 Temporary Redirect", extra=f"Location: {elsewhere}/extract\r\n")
        async with raw_server(says(moved)) as base:
            with pytest.raises(ExtractorUnavailable):
                await made(OfficeServiceExtractor(base), b"x", wire.DOCX)
    assert seen == []


async def test_no_proxy_is_taken_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, closed_port())
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    async with service() as base:
        assert await reason(OfficeServiceExtractor(base)) == "corrupt"


# --- away (criterion 6) ---------------------------------------------------------------------


async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await reader.read()


async def hangs_up(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    line = await request_head(reader)
    if line.startswith(b"GET"):
        writer.write(answers("200 OK"))


@pytest.mark.parametrize(
    "handler",
    [
        silent,
        hangs_up,
        says(answers("503 Service Unavailable")),
        says(answers("500 Internal Server Error")),
        says(answers("404 Not Found")),
        says(answers("408 Request Timeout")),
    ],
    ids=["no answer", "hangs up", "503", "500", "404", "408"],
)
async def test_a_service_that_does_not_serve_is_away(
    handler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(office_client, "_HEALTH_SECONDS", 0.5)
    async with raw_server(handler) as base:
        with pytest.raises(ExtractorUnavailable):
            await made(OfficeServiceExtractor(base), b"x", wire.DOCX)


async def test_a_refused_connection_and_an_unhealthy_service_are_away() -> None:
    async def unhealthy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await request_head(reader)
        writer.write(answers("503 Service Unavailable"))

    async with raw_server(unhealthy) as base:
        for endpoint in (base, closed_port()):
            with pytest.raises(ExtractorUnavailable):
                await made(OfficeServiceExtractor(endpoint), b"x", wire.DOCX)


# --- logs (criterion 7) ---------------------------------------------------------------------


async def test_no_text_and_no_name_is_logged_by_either_side(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    content = inputs.with_entity(wire.XLSX, f"{CANARY}-{CANARY}")
    command = stub(tmp_path, f"print({CANARY!r}); print({CANARY!r}, file=sys.stderr)")
    caplog.set_level(logging.DEBUG)
    async with service(command=command) as base:
        client = OfficeServiceExtractor(base + "/")
        await made(client, inputs.word(), wire.DOCX)
        await made(client, content, wire.XLSX)
        await post(base, b"x", f"text/{CANARY}")
        await post(f"{base}/?name={CANARY}", b"x")
        async with httpx.AsyncClient(trust_env=False) as plain:
            await plain.get(f"{base}/{CANARY}")
    with contextlib.suppress(ExtractorUnavailable):
        await made(OfficeServiceExtractor(f"{closed_port()}/{CANARY}"), b"x", wire.DOCX)

    ours = [r for r in caplog.records if r.name.startswith(("brain", "uvicorn", "httpx"))]
    said = "".join(f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in ours)
    for word in (CANARY, "Preamble words", "HEADER-CANARY", "127.0.0.1"):
        assert word not in said
    records = [r.__dict__["fields"] for r in caplog.records if r.name == office_service.__name__]
    assert records
    assert all(set(f) == {"size", "media_type", "seconds", "outcome"} for f in records)
    assert {f["media_type"] for f in records} == {wire.DOCX, wire.XLSX, None}


@pytest.fixture
def _root_logger() -> Iterator[None]:
    """``main`` configures the process's log: put it back."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.mark.usefixtures("_root_logger")
def test_a_service_that_is_not_the_first_process_does_not_start() -> None:
    with pytest.raises(SystemExit) as caught:
        office_service.main()
    assert caught.value.code == 2


@pytest.mark.usefixtures("_root_logger")
def test_it_reads_where_to_listen_and_no_other_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_HTTP_HOST", "127.0.0.2")
    monkeypatch.setenv("BRAIN_HTTP_PORT", "1234")
    assert office_service.listen_address() == ("127.0.0.2", 1234)
    monkeypatch.setenv("BRAIN_MAX_ITEM_BYTES", "not a number")  # ``Settings()`` would refuse it
    with pytest.raises(SystemExit):
        office_service.main()
