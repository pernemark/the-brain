"""The Tika exchange (M07-4 criteria 2, 3 and 4): the request, outage versus content, the guard's
pass-through and the fallback rule. A fake Tika over ``httpx.MockTransport``; the job runs on a
real database. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.config import Settings
from brain.extraction import tika_extractor
from brain.extraction.document import Document
from brain.extraction.document_policy import stops_fallback
from brain.extraction.errors import ExtractorUnavailable
from brain.extraction.extractor import ExtractionRequest, Extractors
from brain.extraction.extractor_guard import run
from brain.extraction.records import extraction_for, load_document
from brain.extraction.result import ExtractionFailure, ExtractionResult
from brain.extraction.tika_extractor import TikaExtractor
from tests.extraction.job_support import PLAIN, Adapter, World, selection
from tests.extraction.tika_inputs import DOCX, PDF
from tests.extraction.tika_support import ENDPOINT, Chunks, FakeTika, xhtml

pytestmark = pytest.mark.anyio

CONTENT = b"%PDF-1.4 content-canary"
CANARIES = ("tika-canary", "content-canary", "message-canary", "body-canary")


async def guarded(tika: FakeTika, content: bytes = CONTENT, media: str = PDF) -> ExtractionResult:
    selected = Extractors((tika.adapter(),)).candidates(media)[0]
    request = ExtractionRequest(content, media)
    return await run(selected, request, max_bytes=1_000_000, timeout=5.0)


def reason_of(result: ExtractionResult) -> str:
    outcome = result.outcome
    assert type(outcome) is ExtractionFailure
    return outcome.reason


def body(status: str) -> bytes:
    return json.dumps({"status": status, "message": "message-canary stack trace"}).encode()


# --- criterion 2: the request -------------------------------------------------------------------


async def test_the_request_is_one_put_with_the_essence_and_nothing_else() -> None:
    tika = FakeTika()
    await guarded(tika, media=f"{PDF}; charset=x")
    version, put = tika.requests
    assert (version.method, version.url.path) == ("GET", "/tika-canary/version")
    assert (put.method, put.url.path) == ("PUT", "/tika-canary/tika/xml")
    assert put.headers["content-type"] == PDF
    assert put.headers["accept"] == "text/xml"
    assert set(put.headers) <= {
        "host",
        "accept",
        "accept-encoding",
        "connection",
        "content-length",
        "content-type",
        "user-agent",
    }
    assert put.content == CONTENT
    assert not put.url.query


async def test_no_proxy_is_used_and_no_redirect_is_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        seen.append(head.split("\r\n")[0])
        if head.startswith("GET /version "):
            answer = b"HTTP/1.1 200 OK\r\nContent-Length: 17\r\n\r\nApache Tika 4.3.0"
        else:
            answer = b"HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\nContent-Length: 0\r\n\r\n"
        writer.write(answer)
        await writer.drain()
        writer.close()

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "")
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        adapter = TikaExtractor(f"http://127.0.0.1:{port}/")
        with pytest.raises(ExtractorUnavailable):
            await adapter.extract(ExtractionRequest(CONTENT, PDF))
    assert seen == ["GET /version HTTP/1.1", "PUT /tika/xml HTTP/1.1"]


# --- criterion 3: outage versus content ---------------------------------------------------------


def refused(tika: FakeTika) -> None:
    tika.version = httpx.ConnectError("refused")


def refused_at_put(tika: FakeTika) -> None:
    tika.fails = httpx.ConnectError("refused")


def answers(status: int, content: bytes = b"body-canary") -> Any:
    def apply(tika: FakeTika) -> None:
        tika.status, tika.body = status, content

    return apply


def other_version(tika: FakeTika) -> None:
    tika.version = b"Apache Tika 4.2.0"


def version_with_newline(tika: FakeTika) -> None:
    tika.version = b"Apache Tika 4.3.0\n"


def reset_and_no_version(tika: FakeTika) -> None:
    tika.fails = httpx.ReadError("reset")
    answered = tika.handle
    calls = {"version": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            calls["version"] += 1
            if calls["version"] > 1:
                raise httpx.ConnectError("refused")
        return answered(request)

    tika.handle = handle  # type: ignore[method-assign]


def compressed(tika: FakeTika) -> None:
    tika.headers = {"content-encoding": "gzip"}


OUTAGES: dict[str, Any] = {
    "refused": refused,
    "refused at the put": refused_at_put,
    "429": answers(429),
    "302": answers(302),
    "500": answers(500),
    "503 busy": answers(503, body("CLIENT_UNAVAILABLE")),
    "503 no body": answers(503, b""),
    "503 not json": answers(503, b"body-canary"),
    "503 duplicate keys": answers(503, b'{"status":"TIMEOUT","status":"OOM"}'),
    "503 too long": answers(503, b'{"status":"TIMEOUT","x":"' + b"a" * 70_000 + b'"}'),
    "another version": other_version,
    "version with a newline": version_with_newline,
    "reset, version failing": reset_and_no_version,
    "compressed answer": compressed,
}


@pytest.mark.parametrize("name", list(OUTAGES))
async def test_an_outage_fails_the_job_and_writes_nothing(
    name: str, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    source = await world.source()
    _, revision = await world.add(source, "a", CONTENT, media_type=PDF)
    broken = FakeTika()
    OUTAGES[name](broken)
    with pytest.raises(ExtractorUnavailable) as caught:
        await world.run(source, broken.adapter())
    error = caught.value
    assert str(error).startswith("ExtractorUnavailable:")
    assert error.__cause__ is None
    assert error.__context__ is None
    said = f"{error!r} {caplog.text}"
    assert not [canary for canary in CANARIES if canary in said]
    assert await world.rows("SELECT count(*) FROM extractions") == [(0,)]
    assert await world.links() == {}

    await world.run(source, FakeTika().adapter())
    assert (await world.links())[revision][:2] == ("extracted", None)


@pytest.mark.parametrize(
    ("status", "content", "reason"),
    [
        (415, b"", "unsupported_media_type"),
        (413, b"", "too_large"),
        (422, xhtml("<p>partial body-canary</p>"), "corrupt"),
        (503, body("TIMEOUT"), "too_large"),
        (503, body("OOM"), "too_large"),
        (503, body("UNSPECIFIED_CRASH"), "extractor_error"),
        (418, b"", "extractor_error"),
        (204, b"", "extractor_error"),
    ],
)
async def test_a_failure_of_the_content_is_recorded_and_the_job_goes_on(
    status: int, content: bytes, reason: str, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    source = await world.source()
    await world.add(source, "a", CONTENT, media_type=PDF)
    await world.add(source, "b", CONTENT + b" two", media_type=PDF)
    tika = FakeTika()
    tika.status, tika.body = status, content
    await world.run(source, tika.adapter())
    assert [row[:2] for row in (await world.links()).values()] == [("failed", reason)] * 2
    records = await world.rows("SELECT status, reason, result_hash FROM extractions")
    assert records == [("failed", reason, None)] * 2
    assert not [canary for canary in CANARIES if canary in caplog.text]


@pytest.mark.parametrize("truncated", [False, True])
async def test_a_broken_answer_with_a_healthy_tika_is_the_content(truncated: bool) -> None:
    tika = FakeTika()
    if truncated:
        tika.stream = Chunks([b"<html>"], breaks=True)
    else:
        tika.fails = httpx.ReadError("reset")
    assert reason_of(await guarded(tika)) == "extractor_error"
    assert [r.method for r in tika.requests] == ["GET", "PUT", "GET"]


async def test_an_upload_that_breaks_is_an_outage_even_if_tika_answers_again() -> None:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        if head.startswith(b"GET /version "):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 17\r\n\r\nApache Tika 4.3.0")
            await writer.drain()
            writer.close()
        else:
            writer.transport.abort()  # the body is still being sent

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        adapter = TikaExtractor(f"http://127.0.0.1:{port}")
        with pytest.raises(ExtractorUnavailable):
            await adapter.extract(ExtractionRequest(b"a" * 32_000_000, PDF))


@pytest.mark.parametrize("error", [httpx.WriteError, httpx.WriteTimeout])
async def test_a_write_failure_is_an_outage(error: type[httpx.TransportError]) -> None:
    tika = FakeTika()
    tika.fails = error("broken")
    with pytest.raises(ExtractorUnavailable):
        await guarded(tika)


async def test_three_runs_of_500_record_nothing_and_the_fourth_extracts(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a", CONTENT, media_type=PDF)
    tika = FakeTika()
    adapter = tika.adapter()
    tika.status = 500
    for attempt in range(3):
        tika.now = attempt * 61.0
        tika.version = httpx.ReadError("down") if attempt == 1 else b"Apache Tika 4.3.0"
        with pytest.raises(ExtractorUnavailable):
            await world.run(source, adapter)
        assert await world.rows("SELECT count(*) FROM extractions") == [(0,)]
    tika.status, tika.now = 200, 200.0
    await world.run(source, adapter)
    assert (await world.links())[revision][0] == "extracted"
    async with world.connect() as conn:
        record = await extraction_for(conn, revision)
    assert record is not None
    loaded = await load_document(world.store, record)
    assert loaded is not None
    assert [element.text for element in loaded.elements] == ["Fake words."]


async def test_the_version_is_checked_at_most_once_a_minute() -> None:
    tika = FakeTika()
    adapter = tika.adapter()
    request = ExtractionRequest(CONTENT, PDF)
    for now in (0.0, 30.0, 59.0, 61.0, 100.0):
        tika.now = now
        assert type(await adapter.extract(request)) is Document
    assert sum(r.method == "GET" for r in tika.requests) == 2
    tika.now, tika.version = 200.0, b"Apache Tika 5.0.0"
    with pytest.raises(ExtractorUnavailable):
        await adapter.extract(request)
    assert tika.puts() == 5


async def test_an_encrypted_package_makes_no_request() -> None:
    tika = FakeTika()
    sealed = bytes.fromhex("d0cf11e0a1b11ae1") + b"content-canary"
    assert reason_of(await guarded(tika, sealed, DOCX)) == "encrypted"
    assert tika.requests == []
    # A legacy .doc is a compound file by nature: it is sent.
    await guarded(tika, sealed, "application/msword")
    assert tika.puts() == 1


async def test_an_answer_over_the_bound_is_too_large_and_is_not_read_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tika_extractor, "MAX_TIKA_RESPONSE_BYTES", 100)
    tika = FakeTika()
    tika.stream = Chunks([xhtml("")] + [b"a" * 60] * 50)
    assert reason_of(await guarded(tika)) == "too_large"
    assert tika.stream.read <= 3


async def test_the_guard_raises_a_new_unavailable_and_records_nothing() -> None:
    raised = ExtractorUnavailable()

    class Out:
        name, version, family = "out", "1", "fake"
        media_types = frozenset({PLAIN})

        async def extract(self, request: ExtractionRequest) -> Document:
            try:
                raise ValueError(ENDPOINT)
            except ValueError:
                raise raised  # noqa: B904 (the context the guard must drop)

    selected = Extractors((Out(),)).candidates(PLAIN)[0]
    with pytest.raises(ExtractorUnavailable) as caught:
        await run(selected, ExtractionRequest(b"x", PLAIN), max_bytes=9, timeout=1.0)
    assert caught.value is not raised
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_the_adapter_repr_holds_nothing() -> None:
    assert repr(FakeTika().adapter()) == "<TikaExtractor>"


# --- criterion 4: the fallback rule -------------------------------------------------------------


def test_the_rule_names_its_two_cases() -> None:
    assert stops_fallback("encrypted", False)
    assert stops_fallback("too_large", True)
    for reason in ("too_large", "corrupt", "timeout", "extractor_error", None):
        assert not stops_fallback(reason, False)


@pytest.mark.parametrize("first", ["encrypted", "too_large"])
async def test_encrypted_or_an_input_over_the_bound_ends_the_fallback(
    first: str, world: World
) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    bound = None
    if first == "too_large":
        bound = 4
        world.settings = Settings(max_item_bytes=bound)
    primary, second = Adapter(fails="encrypted"), Adapter("second")
    await world.run(source, primary, second)
    assert second.calls == []
    chosen = selection("fake@1,second@1", max_bytes=bound)
    assert await world.links() == {revision: ("failed", first, chosen)}
    assert await world.rows("SELECT extractor FROM extractions") == [("fake",)]
    # The reused record ends it again.
    await world.execute("DELETE FROM revision_extractions")
    await world.run(source, primary, second)
    assert second.calls == []


async def test_an_encrypted_fallback_is_the_outcome(world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    third = Adapter("third")
    await world.run(source, Adapter(fails="corrupt"), Adapter("second", fails="encrypted"), third)
    assert third.calls == []
    assert (await world.links())[revision][:2] == ("failed", "encrypted")


@pytest.mark.parametrize("first", ["too_large", "corrupt"])
async def test_an_adapters_own_bound_or_a_corrupt_file_moves_on(first: str, world: World) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a")
    second = Adapter("second")
    await world.run(source, Adapter(fails=first), second)
    assert len(second.calls) == 1
    assert (await world.links())[revision][:2] == ("extracted", None)


class Poisoned(FakeTika):
    """Answers 500 for one content, every time."""

    def __init__(self, poison: bytes) -> None:
        super().__init__()
        self.poison = poison

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.status = 500 if request.method == "PUT" and request.content == self.poison else 200
        return super().handle(request)


async def test_a_document_that_always_gets_500_does_not_hold_up_its_source(world: World) -> None:
    source = await world.source()
    contents: dict[UUID, bytes] = {}
    for name in "abc":
        _, revision = await world.add(source, name, CONTENT + name.encode(), media_type=PDF)
        contents[revision] = CONTENT + name.encode()
    before, middle, after = sorted(contents)
    adapter = Poisoned(contents[middle]).adapter()

    for attempt in range(1, 6):
        if attempt < 5:  # young, with attempts left
            with pytest.raises(ExtractorUnavailable):
                await world.run(source, adapter, attempts=attempt)
        else:
            await world.run(source, adapter, attempts=attempt)
        assert set(await world.links()) == {before, after}
        assert await world.stalls() == {middle: ("service_unavailable", "tika", attempt)}

    await world.run(source, adapter)  # STALL_RETRIES reached: completes at its first attempt
    assert await world.stalls() == {middle: ("service_unavailable", "tika", 6)}
    assert await world.rows("SELECT count(*) FROM extractions") == [(2,)]
