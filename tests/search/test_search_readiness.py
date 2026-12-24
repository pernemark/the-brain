"""The readiness check of OpenSearch on scripted nodes (M12-19). ``tests/api/test_search_ready.py``
has the same check behind ``/readyz``, on real nodes. Synthetic data only."""

from __future__ import annotations

import asyncio
import gc
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from brain.config import Settings
from brain.core import health
from brain.core.health import Check
from brain.search import search_readiness
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexRejected, IndexUnavailable
from brain.search.search_readiness import search_checks

ALIAS = "synthetic-ready-alias"
MISSING = (404, b'{"error":"alias missing","status":404}')
FOUND = (200, b'{"synthetic-ready-alias-m1-x":{"aliases":{"synthetic-ready-alias":{}}}}')
NONE = (200, b"{}")

Answer = Callable[[str], tuple[int, bytes]]


class Node:
    """An HTTP server on 127.0.0.1 that answers each path by ``answer``, once ``gate`` is open."""

    def __init__(self, answer: Answer, headers: str = "") -> None:
        self.answer = answer
        self.headers = headers
        self.gate = asyncio.Event()
        self.gate.set()
        self.drip = False
        self.requests: list[str] = []
        self.port = 0
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.StreamWriter] = set()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._open.add(writer)
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                method, path, _ = head.decode("latin-1").split("\r\n")[0].split(" ")
                self.requests.append(f"{method} {path}")
                await self.gate.wait()
                if self.drip:
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
                    while True:
                        writer.write(b" ")
                        await writer.drain()
                        await asyncio.sleep(0.05)
                status, body = self.answer(path)
                start = f"HTTP/1.1 {status} Synthetic\r\n{self.headers}"
                writer.write(f"{start}Content-Length: {len(body)}\r\n\r\n".encode() + body)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._open.discard(writer)
            writer.close()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def asked(self) -> None:
        """The first request has arrived."""
        async with asyncio.timeout(10):
            while not self.requests:
                await asyncio.sleep(0.01)

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        self.gate.set()
        for writer in list(self._open):
            writer.close()


@asynccontextmanager
async def node(answer: Answer, headers: str = "") -> AsyncIterator[Node]:
    found = Node(answer, headers)
    await found.start()
    try:
        yield found
    finally:
        await found.stop()


def record_clients(monkeypatch: pytest.MonkeyPatch) -> list[OpenSearchClient]:
    """Every client the check builds from here on."""
    made: list[OpenSearchClient] = []

    class Recorded(OpenSearchClient):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            made.append(self)

    monkeypatch.setattr(search_readiness, "OpenSearchClient", Recorded)
    return made


def all_closed(clients: list[OpenSearchClient]) -> bool:
    return all(client._client.is_closed for client in clients)


def _check(url: str, **values: Any) -> Check:
    return search_checks(Settings(search_url=url, search_index=ALIAS, **values))["search"]


def _absent(path: str) -> tuple[int, bytes]:
    """What OpenSearch answers while the alias has no index."""
    return MISSING if path == f"/{ALIAS}/_alias/{ALIAS}" else NONE


def test_the_check_exists_only_when_the_deployment_set_the_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    default = Settings()
    assert search_checks(default) == {}
    assert list(search_checks(Settings(search_url=default.search_url))) == ["search"]
    monkeypatch.setenv("BRAIN_SEARCH_URL", default.search_url)
    assert list(search_checks(Settings())) == ["search"]


def test_the_check_shows_nothing_of_its_settings() -> None:
    assert repr(_check("http://127.0.0.1:9")) == "<SearchCheck>"


@pytest.mark.anyio
async def test_an_alias_is_ready_with_one_request() -> None:
    async with node(lambda path: FOUND) as found:
        assert await _check(found.url)() is True
        assert found.requests == [f"GET /{ALIAS}/_alias/{ALIAS}"]


@pytest.mark.anyio
async def test_an_absent_alias_is_ready_when_the_node_lists_its_indexes() -> None:
    async with node(_absent) as found:
        assert await _check(found.url)() is True
        assert found.requests == [f"GET /{ALIAS}/_alias/{ALIAS}", f"GET /{ALIAS}-m*/_alias"]


@pytest.mark.anyio
@pytest.mark.parametrize("second", [MISSING, (404, b"not found"), (200, b"<html>"), (403, b"{}")])
async def test_a_404_alone_is_not_ready(second: tuple[int, bytes]) -> None:
    """Another server, or a proxy with no route, answers 404 to everything."""
    async with node(
        lambda path: MISSING if path.startswith(f"/{ALIAS}/_alias") else second
    ) as found:
        with pytest.raises(IndexRejected):
            await _check(found.url)()


@pytest.mark.anyio
async def test_callers_share_the_running_check_and_nothing_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients = record_clients(monkeypatch)
    async with node(lambda path: (401, b"")) as found:
        found.gate.clear()
        check = _check(found.url)
        callers = [asyncio.ensure_future(check()) for _ in range(20)]
        await found.asked()
        callers[0].cancel()  # the caller that started it leaves; the others still get the answer
        await asyncio.sleep(0.05)
        found.gate.set()
        results = await asyncio.gather(*callers, return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError)
        assert {type(result) for result in results[1:]} == {IndexRejected}
        assert len(found.requests) == len(clients) == 1

        found.answer = lambda path: FOUND
        assert await check() is True  # the failure is not remembered
        assert len(found.requests) == len(clients) == 2
    assert all_closed(clients)


@pytest.mark.anyio
async def test_a_check_nobody_waits_for_ends_without_a_word(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="asyncio")
    clients = record_clients(monkeypatch)
    async with node(lambda path: (500, b"")) as found:
        found.gate.clear()
        check = _check(found.url)
        caller = asyncio.ensure_future(check())
        await found.asked()
        caller.cancel()
        await asyncio.wait((caller,))
        found.gate.set()
        for _ in range(200):
            if all_closed(clients):
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.01)
        del check, caller
        gc.collect()
        await asyncio.sleep(0)
    assert len(clients) == 1
    assert all_closed(clients)
    assert "never retrieved" not in caplog.text


@pytest.mark.anyio
async def test_an_answer_that_never_ends_ends_with_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each piece arrives within the request's time-out, so only the check's own bound ends it."""
    monkeypatch.setattr(search_readiness, "CHECK_TIMEOUT_SECONDS", 0.5)
    clients = record_clients(monkeypatch)
    async with node(lambda path: FOUND) as found:
        found.drip = True
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            await _check(found.url)()
        assert time.monotonic() - started < 3
    assert len(clients) == 1
    assert all_closed(clients)


@pytest.mark.anyio
@pytest.mark.parametrize(("configured", "used"), [(0.2, 0.2), (30.0, 3.0), (300.0, 3.0)])
async def test_the_request_time_out(
    monkeypatch: pytest.MonkeyPatch, configured: float, used: float
) -> None:
    clients = record_clients(monkeypatch)
    async with node(lambda path: FOUND) as found:
        await _check(found.url, search_timeout_seconds=configured)()
        assert clients[0]._client.timeout.read == used
        if used < 1:
            found.gate.clear()
            with pytest.raises(IndexUnavailable):
                await _check(found.url, search_timeout_seconds=configured)()
    assert used < health.CHECK_TIMEOUT_SECONDS


def test_the_client_library_does_not_log_the_endpoint() -> None:
    logger = logging.getLogger("httpx")
    before = logger.level
    try:
        logger.setLevel(logging.NOTSET)
        search_checks(Settings())
        assert logger.level == logging.NOTSET
        _check("http://127.0.0.1:9")
        assert logger.level == logging.WARNING
    finally:
        logger.setLevel(before)
