"""The real transport: pinned to the checked addresses, TLS on the name, no proxy (M04-1 7).

Each test runs a server on 127.0.0.1 with an allow-list entry for its port, a fake resolver and
the real transport. Host names are synthetic (``.test``); nothing leaves the loopback interface.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
import time
from dataclasses import replace
from ipaddress import ip_address
from pathlib import Path
from typing import Any

import pytest
import trustme

from brain.core import fetch_transport
from brain.core.connector_errors import FetchFailed, FetchRefused
from brain.core.fetch_adapters import Hop
from brain.core.fetch_client import Fetcher
from brain.core.fetch_policy import parse_url
from brain.core.fetch_settings import for_source
from brain.core.fetch_transport import HttpTransport
from brain.testing.fake_fetch import Answer, FakeResolver
from tests.core.fetch_servers import listener, serve
from tests.core.fetch_support import SOURCE, entry, settings

pytestmark = pytest.mark.anyio


@pytest.fixture
def connects(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every ``socket.connect`` target (asyncio's ``sock_connect`` calls it)."""
    seen: list[object] = []
    original = socket.socket.connect

    def recording(self: socket.socket, address: Any) -> None:
        seen.append(address)
        original(self, address)

    monkeypatch.setattr(socket.socket, "connect", recording)
    return seen


class SpyTransport:
    def __init__(self, inner: HttpTransport) -> None:
        self.inner = inner
        self.hops: list[Hop] = []

    async def send(self, hop: Hop) -> Any:
        self.hops.append(hop)
        return await self.inner.send(hop)


def fetcher(
    answers: dict[str, Answer],
    allow: list[dict[str, Any]],
    *,
    ca_file: Path | None = None,
    **overrides: Any,
) -> tuple[Fetcher, FakeResolver, SpyTransport]:
    configured = settings(allow, fetch_ca_file=ca_file, **overrides)
    resolver = FakeResolver(answers)
    transport = SpyTransport(HttpTransport(configured.fetch_ca_file))
    return Fetcher(for_source(configured, SOURCE), resolver, transport), resolver, transport


async def test_rebinding_is_pinned(connects: list[object]) -> None:
    def rebinding(earlier: int) -> tuple[str, ...]:
        return ("127.0.0.1",) if earlier == 0 else ("10.0.0.1",)

    async with serve() as server:
        allow = [entry("rebind.test", [server.port], ["127.0.0.1/32"])]
        client, resolver, _ = fetcher({"rebind.test": rebinding}, allow)
        response = await client.get(f"http://rebind.test:{server.port}/x")
    assert response.status == 200
    assert response.content == b"hello"
    assert resolver.calls == [("rebind.test", server.port)]
    assert connects == [("127.0.0.1", server.port)]
    assert server.requests[0].startswith(b"GET /x HTTP/1.1\r\n")
    assert f"Host: rebind.test:{server.port}\r\n".encode() in server.requests[0]


async def test_mixed_answers_refused(connects: list[object]) -> None:
    client, resolver, transport = fetcher({"mixed.test": ("100.128.0.1", "127.0.0.1")}, [])
    with pytest.raises(FetchRefused) as info:
        await client.get("http://mixed.test/")
    assert info.value.reason == "address"
    assert transport.hops == []
    assert connects == []
    assert resolver.calls == [("mixed.test", 80)]


async def test_transport_refuses_unchecked_target(connects: list[object]) -> None:
    async with serve() as server:
        allow = [entry("pinned.test", [server.port], ["127.0.0.1/32"])]
        configured = settings(allow)
        policy = for_source(configured, SOURCE)
        good = Hop(
            "GET",
            parse_url(f"http://pinned.test:{server.port}/"),
            (ip_address("127.0.0.1"),),
            (("Host", f"pinned.test:{server.port}"),),
            None,
            b"",
            policy,
        )
        transport = HttpTransport(None)
        response = await transport.send(good)
        await response.aclose()
        assert len(connects) == 1
        unchecked = [
            replace(good, addresses=(ip_address("127.0.0.2"),)),
            replace(good, addresses=(ip_address("127.0.0.1"), ip_address("10.0.0.1"))),
            replace(good, addresses=(ip_address("169.254.169.254"),)),
            replace(good, addresses=()),
            replace(good, url=parse_url(f"http://other.test:{server.port}/")),
            replace(good, url=parse_url("http://pinned.test:1/")),
        ]
        for hop in unchecked:
            with pytest.raises(FetchRefused):
                await transport.send(hop)
    assert len(connects) == 1


@pytest.fixture(scope="module")
def ca() -> trustme.CA:
    return trustme.CA()


async def test_tls_verifies_the_name(ca: trustme.CA, tmp_path: Path) -> None:
    ca_file = tmp_path / "ca.pem"
    ca.cert_pem.write_to_path(str(ca_file))
    for name, expected in (("site.test", None), ("other.test", "tls")):
        server_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ca.issue_cert(name).configure_cert(server_context)
        async with serve(tls=server_context) as server:
            allow = [entry("site.test", [server.port], ["127.0.0.1/32"])]
            client, _, _ = fetcher({"site.test": ("127.0.0.1",)}, allow, ca_file=ca_file)
            url = f"https://site.test:{server.port}/"
            if expected is None:
                response = await client.get(url)
                assert response.content == b"hello"
                # A certificate for the address, not the name, would not do either.
            else:
                with pytest.raises(FetchFailed) as info:
                    await client.get(url)
                assert info.value.reason == expected
    # Without the test CA the certificate is untrusted.
    server_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert("site.test").configure_cert(server_context)
    async with serve(tls=server_context) as server:
        allow = [entry("site.test", [server.port], ["127.0.0.1/32"])]
        client, _, _ = fetcher({"site.test": ("127.0.0.1",)}, allow)
        with pytest.raises(FetchFailed) as info:
            await client.get(f"https://site.test:{server.port}/")
        assert info.value.reason == "tls"


async def test_tls_with_a_certificate_for_the_address_only_fails(
    ca: trustme.CA, tmp_path: Path
) -> None:
    ca_file = tmp_path / "ca.pem"
    ca.cert_pem.write_to_path(str(ca_file))
    server_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert("127.0.0.1").configure_cert(server_context)
    async with serve(tls=server_context) as server:
        allow = [entry("site.test", [server.port], ["127.0.0.1/32"])]
        client, _, _ = fetcher({"site.test": ("127.0.0.1",)}, allow, ca_file=ca_file)
        with pytest.raises(FetchFailed) as info:
            await client.get(f"https://site.test:{server.port}/")
        assert info.value.reason == "tls"


PROXY_VARIABLES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


async def test_proxy_environment_ignored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ca: trustme.CA
) -> None:
    ca_file = tmp_path / "ca.pem"
    ca.cert_pem.write_to_path(str(ca_file))
    (tmp_path / ".netrc").write_text("machine env.test login netrc-user password netrc-pass\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NETRC", str(tmp_path / ".netrc"))
    async with listener() as proxy, serve() as server:
        proxy_url = f"http://127.0.0.1:{proxy.port}"
        for name in PROXY_VARIABLES:
            monkeypatch.setenv(name, proxy_url)
            monkeypatch.setenv(name.lower(), proxy_url)
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("no_proxy", "")
        for name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
            monkeypatch.setenv(name, str(ca_file))
        monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))
        fetch_transport.tls_context.cache_clear()
        allow = [entry("env.test", [server.port], ["127.0.0.1/32"])]
        client, _, _ = fetcher({"env.test": ("127.0.0.1",)}, allow)
        response = await client.get(f"http://env.test:{server.port}/")
        assert response.status == 200
        assert proxy.connections == 0
        assert b"authorization" not in server.requests[0].lower()
        # The CA named only by SSL_CERT_FILE is not trusted: the environment is not read.
        server_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ca.issue_cert("env.test").configure_cert(server_context)
        async with serve(tls=server_context) as tls_server:
            allow = [entry("env.test", [tls_server.port], ["127.0.0.1/32"])]
            client, _, _ = fetcher({"env.test": ("127.0.0.1",)}, allow)
            with pytest.raises(FetchFailed) as info:
                await client.get(f"https://env.test:{tls_server.port}/")
            assert info.value.reason == "tls"
        assert proxy.connections == 0
    fetch_transport.tls_context.cache_clear()


async def test_one_connection_per_hop_closed_after_the_response() -> None:
    async with serve() as server:
        allow = [entry("a.test", [server.port], ["127.0.0.1/32"])]
        client, _, _ = fetcher({"a.test": ("127.0.0.1",)}, allow)
        for _ in range(3):
            await client.get(f"http://a.test:{server.port}/")
        for _ in range(50):
            if server.closed == 3:
                break
            await asyncio.sleep(0.02)
    assert server.connections == 3
    assert server.closed == 3


async def test_status_and_header_errors_from_a_real_server() -> None:
    big = (
        b"HTTP/1.1 200 OK\r\n"
        + b"".join(b"X-%d: " % i + b"v" * 1000 + b"\r\n" for i in range(90))
        + b"Content-Length: 0\r\n\r\n"
    )
    many = (
        b"HTTP/1.1 200 OK\r\n"
        + b"".join(b"X-%d: v\r\n" % i for i in range(101))
        + (b"Content-Length: 0\r\n\r\n")
    )
    informational = b"HTTP/1.1 100 Continue\r\n\r\n" + (
        b"HTTP/1.1 204 No Content\r\nX-Final: yes\r\n\r\n"
    )
    latin = b"HTTP/1.1 200 OK\r\nX-L: caf\xe9\r\nContent-Length: 0\r\n\r\n"
    short = b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\nConnection: close\r\n\r\nabc"
    middle = (
        b"HTTP/1.1 200 OK\r\n"
        + b"".join(b"X-%d: " % i + b"v" * 1000 + b"\r\n" for i in range(70))
        + b"Content-Length: 0\r\n\r\n"
    )  # over the layer's limit, under h11's buffer bound
    cases: list[tuple[bytes, str | None]] = [
        (big, "headers_too_large"),
        (middle, "headers_too_large"),
        (many, "headers_too_large"),
        (informational, None),
        (latin, None),
        (short, "protocol"),
        (b"NOT HTTP\r\n\r\n", "protocol"),
    ]
    for raw, expected in cases:
        async with serve(raw, close=True) as server:
            allow = [entry("r.test", [server.port], ["127.0.0.1/32"])]
            client, _, _ = fetcher({"r.test": ("127.0.0.1",)}, allow, fetch_read_timeout_seconds=5)
            url = f"http://r.test:{server.port}/"
            if expected is None:
                response = await client.get(url)
                assert response.status in (200, 204)
                assert response.header("x-l") is None
            else:
                with pytest.raises(FetchFailed) as info:
                    await client.get(url)
                assert info.value.reason == expected, raw[:40]


async def test_connect_refused_is_connect() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    allow = [entry("closed.test", [port], ["127.0.0.1/32"])]
    client, _, _ = fetcher({"closed.test": ("127.0.0.1",)}, allow)
    with pytest.raises(FetchFailed) as info:
        await client.get(f"http://closed.test:{port}/")
    assert info.value.reason == "connect"


CHUNKED = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1\r\nx\r\n"
BLANKS = b" " * 60_000
SLOW_LINES = {  # each ends so that h11 looks at it: with the empty line, or with its CRLF
    "header": b"HTTP/1.1 200 OK\r\na:" + BLANKS + b"a\0\r\n\r\n",
    "trailer": CHUNKED + b"0\r\na:" + BLANKS + b"a\0\r\n\r\n",
    "chunk": CHUNKED + b"1;x" + BLANKS + b"\n\r\n",
}


@pytest.mark.parametrize("answer", SLOW_LINES.values(), ids=SLOW_LINES.keys())
async def test_an_answer_with_a_line_of_blanks_does_not_hold_the_loop(answer: bytes) -> None:
    """Criterion 4 of M12-102. How long the loop was held is counted in the CPU of its thread
    between two turns of a task beside the request, so a busy machine changes nothing."""
    held = 0.0

    async def tick() -> None:
        nonlocal held
        while True:
            began = time.thread_time()
            await asyncio.sleep(0.005)
            held = max(held, time.thread_time() - began)

    async with serve(answer, close=True) as server:
        allowed = [entry("r.test", [server.port], ["127.0.0.1/32"])]
        client, _, _ = fetcher({"r.test": ("127.0.0.1",)}, allowed)
        ticking = asyncio.create_task(tick())
        await asyncio.sleep(0)  # it has begun to count
        began = time.thread_time()
        with pytest.raises(FetchFailed) as caught:
            await client.get(f"http://r.test:{server.port}/")
        used = time.thread_time() - began
        await asyncio.sleep(0.01)  # one more turn, which ends what was held last
        ticking.cancel()
    assert caught.value.reason == "protocol"
    assert used < 1
    assert held < 0.5
