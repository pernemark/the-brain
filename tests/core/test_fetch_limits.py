"""Limits on the response: size, decompression, headers, content type, time (M04-1 criterion 8).

Replay transport unless stated; the slow-server test uses the real transport on loopback.
"""

from __future__ import annotations

import asyncio
import gzip
import random
import time
import tracemalloc
import zlib
from collections.abc import AsyncIterator, Iterator

import pytest

from brain.core.connector_errors import FetchFailed, FetchRefused, ResponseTooLarge
from brain.core.fetch_client import Fetcher
from brain.core.fetch_header_policy import MAX_RESPONSE_HEADER_BYTES, MAX_RESPONSE_HEADERS
from brain.core.fetch_settings import for_source
from brain.core.fetch_transport import HttpTransport
from brain.testing.fake_fetch import CHUNK, Exchange, FakeResolver
from tests.core.fetch_support import SITE, SOURCE, entry, ok, rig, settings

pytestmark = pytest.mark.anyio

LIMIT = 1024 * 1024
TEN_GIB = 10 * 1024**3


class Counted:
    """A body stream that counts what was read from it."""

    def __init__(self, chunks: Iterator[bytes]) -> None:
        self.chunks = chunks
        self.read = 0
        self.started = False

    def __iter__(self) -> Iterator[bytes]:
        self.started = True
        for chunk in self.chunks:
            self.read += len(chunk)
            yield chunk


def gzip_bomb() -> Iterator[bytes]:
    """10 GiB of zeros, gzip-compressed, generated as a stream (never stored), in chunks of
    :data:`CHUNK` coded bytes (each about 64 MiB decoded)."""
    block = bytes(1024 * 1024)
    compressor = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    pending = b""
    for _ in range(TEN_GIB // len(block)):
        pending += compressor.compress(block)
        while len(pending) >= CHUNK:
            yield pending[:CHUNK]
            pending = pending[CHUNK:]
    yield pending + compressor.flush()


def _get(body: object, headers: tuple[tuple[str, str], ...]) -> Exchange:
    return Exchange("GET", f"{SITE}/", 200, headers, body)  # type: ignore[arg-type]


async def test_a_gzip_bomb_stops_within_the_limit_and_bounded_memory() -> None:
    stream = Counted(gzip_bomb())
    r = rig([_get(stream, (("Content-Encoding", "gzip"),))], max_item_bytes=LIMIT)
    tracemalloc.start()
    try:
        with pytest.raises(ResponseTooLarge):
            await r.fetcher.get(SITE)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert stream.read <= LIMIT + CHUNK
    assert peak < 8 * LIMIT, peak


async def test_an_endless_body_stops_after_the_limit_plus_one_chunk() -> None:
    def endless() -> Iterator[bytes]:
        while True:
            yield b"x" * CHUNK

    stream = Counted(endless())
    r = rig([_get(stream, ())], max_item_bytes=LIMIT)
    with pytest.raises(ResponseTooLarge) as info:
        await r.fetcher.get(SITE)
    assert info.value.reason == "too_large"
    assert stream.read <= LIMIT + CHUNK


async def test_the_size_limit_is_exact() -> None:
    r = rig([_get(b"x" * LIMIT, ())], max_item_bytes=LIMIT)
    assert len((await r.fetcher.get(SITE)).content) == LIMIT
    r = rig([_get(b"x" * (LIMIT + 1), ())], max_item_bytes=LIMIT)
    with pytest.raises(ResponseTooLarge):
        await r.fetcher.get(SITE)
    r = rig([_get(b"x" * 11, ())])
    with pytest.raises(ResponseTooLarge):
        await r.fetcher.get(SITE, max_bytes=10)


async def test_the_decoded_size_limit_is_exact() -> None:
    exact = gzip.compress(b"z" * LIMIT)
    r = rig([_get(exact, (("Content-Encoding", "gzip"),))], max_item_bytes=LIMIT)
    assert len((await r.fetcher.get(SITE)).content) == LIMIT
    over = gzip.compress(b"z" * (LIMIT + 1))
    r = rig([_get(over, (("Content-Encoding", "gzip"),))], max_item_bytes=LIMIT)
    with pytest.raises(ResponseTooLarge):
        await r.fetcher.get(SITE)


async def test_a_content_length_over_the_limit_reads_no_body() -> None:
    stream = Counted(iter([b"x" * 10]))
    r = rig([_get(stream, (("Content-Length", str(LIMIT + 1)),))], max_item_bytes=LIMIT)
    with pytest.raises(ResponseTooLarge):
        await r.fetcher.get(SITE)
    assert not stream.started


@pytest.mark.parametrize(("declared", "body"), [("5", b"1234"), ("3", b"1234"), ("x", b"1")])
async def test_a_body_that_disagrees_with_its_content_length_is_protocol(
    declared: str, body: bytes
) -> None:
    r = rig([_get(body, (("Content-Length", declared),))])
    with pytest.raises(FetchFailed) as info:
        await r.fetcher.get(SITE)
    assert info.value.reason == "protocol"


async def test_header_count_limit() -> None:
    fields = tuple((f"X-H{i}", "v") for i in range(MAX_RESPONSE_HEADERS))
    r = rig([_get(b"", fields)])
    assert len((await r.fetcher.get(SITE)).headers) == MAX_RESPONSE_HEADERS
    r = rig([_get(b"", (*fields, ("X-One-More", "v")))])
    with pytest.raises(FetchFailed) as info:
        await r.fetcher.get(SITE)
    assert info.value.reason == "headers_too_large"


async def test_header_bytes_limit() -> None:
    def block(total: int) -> tuple[tuple[str, str], ...]:
        size = total // 10 - 3
        fields = [(f"X-{i}", "v" * size) for i in range(10)]
        used = sum(len(n) + len(v) for n, v in fields)
        fields.append(("X-Z", "w" * (total - used - 3)))
        return tuple(fields)

    exact = block(MAX_RESPONSE_HEADER_BYTES)
    assert sum(len(n) + len(v) for n, v in exact) == MAX_RESPONSE_HEADER_BYTES
    r = rig([_get(b"", exact)])
    await r.fetcher.get(SITE)
    r = rig([_get(b"", block(MAX_RESPONSE_HEADER_BYTES + 1))])
    with pytest.raises(FetchFailed) as info:
        await r.fetcher.get(SITE)
    assert info.value.reason == "headers_too_large"


@pytest.mark.parametrize("coding", ["br", "gzip, gzip", "gzip, deflate", "compress", "zstd"])
async def test_unsupported_or_stacked_codings_are_encoding(coding: str) -> None:
    stream = Counted(iter([b"data"]))
    r = rig([_get(stream, (("Content-Encoding", coding),))])
    with pytest.raises(FetchFailed) as info:
        await r.fetcher.get(SITE)
    assert info.value.reason == "encoding"
    assert not stream.started


async def test_two_content_encoding_lines_are_encoding() -> None:
    """Two header lines are two codings, as the comma form is (RFC 9110 section 5.3)."""
    stream = Counted(iter([gzip.compress(gzip.compress(b"data"))]))
    coded = (("Content-Encoding", "gzip"), ("Content-Encoding", "gzip"))
    r = rig([_get(stream, coded)])
    with pytest.raises(FetchFailed) as info:
        await r.fetcher.get(SITE)
    assert info.value.reason == "encoding"
    assert not stream.started


async def test_a_304_returns_no_body() -> None:
    r = rig([Exchange("GET", f"{SITE}/", 304, (), b"stale body")])
    response = await r.fetcher.get(SITE)
    assert response.status == 304
    assert response.content == b""


@pytest.mark.parametrize(
    ("coding", "body"),
    [
        ("gzip", gzip.compress(b"payload")),
        ("x-gzip", gzip.compress(b"payload")),
        ("GZIP", gzip.compress(b"payload")),
        ("deflate", zlib.compress(b"payload")),
        ("deflate", zlib.compress(b"payload")[2:-4]),  # raw deflate, as some servers send
        ("identity", b"payload"),
        ("identity, gzip", gzip.compress(b"payload")),
    ],
)
async def test_supported_codings_decode(coding: str, body: bytes) -> None:
    r = rig([_get(body, (("Content-Encoding", coding),))])
    assert (await r.fetcher.get(SITE)).content == b"payload"


@pytest.mark.parametrize(
    "body",
    [
        b"not gzip at all",
        gzip.compress(b"payload")[:-6],  # truncated
        gzip.compress(b"payload") + b"trailing",
        gzip.compress(b"payload")[:10] + b"\xff" * 20,
    ],
)
async def test_corrupt_coded_data_is_encoding(body: bytes) -> None:
    r = rig([_get(body, (("Content-Encoding", "gzip"),))])
    with pytest.raises(FetchFailed) as info:
        await r.fetcher.get(SITE)
    assert info.value.reason == "encoding"


async def test_the_layer_asks_for_gzip_and_deflate_only() -> None:
    r = rig([_get(b"", ())])
    await r.fetcher.get(SITE)
    assert r.transport.sent[0].header("accept-encoding") == "gzip, deflate"


async def test_content_type_outside_accept_reads_no_body() -> None:
    stream = Counted(iter([b"<html>"]))
    r = rig([_get(stream, (("Content-Type", "text/html"),))])
    with pytest.raises(FetchFailed) as info:
        await r.fetcher.get(SITE, accept=("application/json",))
    assert info.value.reason == "content_type"
    assert not stream.started
    missing = rig([_get(b"{}", ())])
    with pytest.raises(FetchFailed):
        await missing.fetcher.get(SITE, accept=("application/json",))
    good = rig([_get(b"{}", (("Content-Type", "application/json; charset=utf-8"),))])
    response = await good.fetcher.get(SITE, accept=("text/*", "application/json"))
    assert response.content == b"{}"
    assert good.transport.sent[0].header("accept") == "text/*, application/json"
    unchanged = rig([Exchange("GET", f"{SITE}/", 304, (), b"")])
    assert (await unchanged.fetcher.get(SITE, accept=("application/json",))).status == 304


async def test_status_outside_200_to_599_is_protocol() -> None:
    for status in (101, 199, 600, 99):
        r = rig([Exchange("GET", f"{SITE}/", status, (), b"")])
        with pytest.raises(FetchFailed) as info:
            await r.fetcher.get(SITE)
        assert info.value.reason == "protocol"


async def test_a_slow_replayed_body_stops_at_the_call_deadline() -> None:
    async def slow() -> AsyncIterator[bytes]:
        while True:
            await asyncio.sleep(0.05)
            yield b"x"

    r = rig([_get(slow(), ())])
    with pytest.raises(FetchFailed) as info:
        await r.fetcher.get(SITE, timeout=0.3)
    assert info.value.reason == "timeout"


async def test_a_slow_server_stops_at_the_total_deadline() -> None:
    """Real transport on loopback: one byte a second, each read within the per-read time-out,
    and the whole request stops at the total deadline."""

    writers: list[asyncio.StreamWriter] = []

    async def dribble(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n")
        try:
            for _ in range(100):
                await writer.drain()
                await asyncio.sleep(1)
                writer.write(b"x")
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(dribble, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    configured = settings(
        [entry("slow.test", [port], ["127.0.0.1/32"])],
        fetch_read_timeout_seconds=2,
        fetch_total_timeout_seconds=3,
    )
    fetcher = Fetcher(
        for_source(configured, SOURCE),
        FakeResolver({"slow.test": ("127.0.0.1",)}),
        HttpTransport(None),
    )
    started = time.monotonic()
    try:
        with pytest.raises(FetchFailed) as info:
            await fetcher.get(f"http://slow.test:{port}/")
    finally:
        server.close()
        for writer in writers:
            writer.close()
        await server.wait_closed()
    elapsed = time.monotonic() - started
    assert info.value.reason == "timeout"
    assert 2.5 <= elapsed < 6, elapsed


async def test_a_coded_body_over_the_limit_is_too_large_although_it_decodes_within() -> None:
    """The bytes received are limited as well as the decoded bytes: incompressible data
    gzip-coded is a little longer than itself."""
    plain = random.Random(7).randbytes(LIMIT)
    coded = gzip.compress(plain)
    assert len(coded) > LIMIT
    r = rig([_get(coded, (("Content-Encoding", "gzip"),))], max_item_bytes=LIMIT)
    with pytest.raises(ResponseTooLarge):
        await r.fetcher.get(SITE)


# The criterion's bound, written out here so a change to the module's constant turns this red.
DNS_ANSWERS_BOUND = 32


async def test_the_dns_answer_bound_is_exact() -> None:
    many = tuple(f"100.128.0.{i}" for i in range(1, DNS_ANSWERS_BOUND + 2))
    r = rig([ok(f"{SITE}/")], answers={"site.test": many[:DNS_ANSWERS_BOUND]})
    assert (await r.fetcher.get(SITE)).status == 200
    assert len(r.transport.asked[0].addresses) == DNS_ANSWERS_BOUND
    r = rig([], answers={"site.test": many})
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.get(SITE)
    assert info.value.reason == "address"
    assert r.transport.asked == []
