"""The read API's limits hold for tool calls (M10-7 criterion 8), and what fails says nothing
(criterion 9). ``create_app`` on real PostgreSQL. Synthetic data only."""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Response

from brain.api.snapshot import Connection
from brain.testing.fake_identity import FakeAuthenticator
from tests.api.bound_support import Bounded, bounded_world
from tests.api.item_support import item_world
from tests.api.read_support import pool_settings, reads_app
from tests.api.run_support import CountingAuthenticator
from tests.api.search_support import people, search_world
from tests.mcp.support import (
    LEGACY,
    MODERN,
    Headers,
    Mcp,
    Told,
    listening,
    mcp_over,
    message,
    protocol_headers,
    until,
)

pytestmark = pytest.mark.anyio

NEEDLE = {"query": "needle"}
UNAVAILABLE = Told("unavailable", True)
CANARY = "LEAKCANARYM107"
PEER = ("198.51.100.7", 40000)
OTHER = ("198.51.100.8", 40000)
SLOW: dict[str, Any] = {"api_rate_limit_per_second": 0.05, "api_rate_limit_burst": 2}


@asynccontextmanager
async def limited(**settings: Any) -> AsyncIterator[Mcp]:
    async with (
        search_world(**SLOW, **settings) as made,
        mcp_over(made.reads.app, made.reads.fake, made.reads.authenticator) as mcp,
    ):
        yield mcp


def forwarded(address: str) -> Headers:
    return [("X-Forwarded-For", address)]


# --- 8: limits ------------------------------------------------------------------------------------


async def test_a_client_over_its_rate_waits(mode: str) -> None:
    """The API's own bucket, by the address of the client that called the tool."""
    async with limited() as mcp:
        own = mcp.bearer()
        for _ in range(2):
            assert not (await mcp.call("search", NEEDLE, own, mode=mode)).error
        over = await mcp.call("search", NEEDLE, own, mode=mode)
        name, seconds = over.text.split(" ")
        assert (name, over.error) == ("rate_limited", True)
        assert 1 <= int(seconds) <= 20
        same = await mcp.direct("/search", own, PEER, query="needle")
        assert (same.status_code, same.json()) == (429, {"detail": "rate_limited"})
        assert abs(int(same.headers["retry-after"]) - int(seconds)) <= 2
        # an untrusted peer's header does not choose the bucket
        named = [*own, *forwarded("203.0.113.9")]
        assert (await mcp.call("search", NEEDLE, named, mode=mode)).text.startswith("rate_limited ")
        assert not (await mcp.call("search", NEEDLE, own, mode=mode, client=OTHER)).error


async def test_a_client_behind_a_trusted_proxy_has_its_own_rate(mode: str) -> None:
    async with limited(api_trusted_proxies=["198.51.100.0/24"]) as mcp:
        own = mcp.bearer()
        one, two = [*own, *forwarded("203.0.113.1")], [*own, *forwarded("203.0.113.2")]
        errors = [(await mcp.call("search", NEEDLE, one, mode=mode)).error for _ in range(3)]
        assert errors == [False, False, True]
        assert not (await mcp.call("search", NEEDLE, two, mode=mode)).error
        assert (await mcp.call("search", NEEDLE, one, mode=mode, client=OTHER)).error


@asynccontextmanager
async def bounded(**settings: Any) -> AsyncIterator[tuple[Bounded, Mcp]]:
    async with (
        bounded_world(database_pool_max=4, **settings) as w,
        mcp_over(w.reads.app, w.reads.fake, w.reads.authenticator) as mcp,
    ):
        yield w, mcp


async def test_searches_over_the_bound_are_refused_in_time(mode: str) -> None:
    """At most ``searches_max`` (2 of a pool of 4) at once; ``related`` answers meanwhile."""
    async with bounded(api_run_timeout_seconds=4) as (w, mcp):

        async def search(number: int) -> Told:
            sent = [*mcp.bearer(), ("X-Request-ID", f"s{number}")]
            return await mcp.call("search", NEEDLE, sent, mode=mode)

        held = [asyncio.create_task(search(n)) for n in range(2)]
        await until(lambda: len(w.inside) == 2)
        started = time.perf_counter()
        third = asyncio.create_task(search(3))
        related = await mcp.call("related", {"asset": str(w.item.asset)}, mode=mode)
        assert not related.error
        assert not third.done()
        assert await third == UNAVAILABLE
        assert 0.9 <= time.perf_counter() - started < 3
        assert (len(w.inside), w.factory.open) == (2, 2)
        w.gate.set()
        assert [answer.error for answer in await asyncio.gather(*held)] == [False, False]


# --- 9: failures ----------------------------------------------------------------------------------


def said(caplog: pytest.LogCaptureFixture) -> str:
    """Everything the log records hold, tracebacks included."""
    plain = logging.Formatter()
    return "\n".join(
        f"{plain.format(record)} {record.args} {record.__dict__.get('fields')}"
        for record in caplog.records
    )


async def test_without_the_database_every_tool_is_unavailable(
    db_url: str, tmp_path: Path, mode: str
) -> None:
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))  # bound and not listening: a connection is refused
        settings = pool_settings(
            db_url, tmp_path, database_port=closed.getsockname()[1], api_run_timeout_seconds=1
        )
        reads = reads_app(settings, mapping=people())
        async with mcp_over(reads.app, reads.fake, reads.authenticator) as mcp:
            asset = "00000000-0000-4000-8000-00000000dead"
            for name, arguments in (
                ("search", NEEDLE),
                ("read", {"asset": asset}),
                ("related", {"asset": asset}),
            ):
                assert await mcp.call(name, arguments, mode=mode) == UNAVAILABLE


async def test_without_an_engine_search_is_unavailable(
    mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with bounded() as (w, mcp):
        w.gate.set()
        w.documents.failing = w.files.failing = True
        with caplog.at_level(logging.DEBUG):
            assert await mcp.call("search", NEEDLE, mode=mode) == UNAVAILABLE
        assert "synthetic engine failure" not in said(caplog)
        assert not (await mcp.call("related", {"asset": str(w.item.asset)}, mode=mode)).error


async def test_without_the_store_read_is_unavailable(
    db_url: str, mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with item_world(db_url) as w:
        item = await w.item()
        async with mcp_over(w.reads.app, w.reads.fake, w.reads.authenticator) as mcp:
            w.store.failure = RuntimeError(CANARY)
            with caplog.at_level(logging.DEBUG):
                assert await mcp.call("read", {"asset": str(item.asset)}, mode=mode) == UNAVAILABLE
            assert CANARY not in said(caplog)
            w.store.failure = None
            assert not (await mcp.call("read", {"asset": str(item.asset)}, mode=mode)).error


def stub(answer: Any) -> tuple[FastAPI, FakeAuthenticator, CountingAuthenticator]:
    """In place of the read API: an app whose every route is ``answer``."""
    api, fake = FastAPI(), FakeAuthenticator()
    api.add_api_route("/{path:path}", answer, methods=["GET"])
    return api, fake, CountingAuthenticator(fake)


class SyntheticFailure(Exception):
    pass


async def test_an_exception_of_the_read_api_is_unavailable(
    mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    """It never reaches the SDK, which would log its message."""

    async def raising() -> Response:
        raise SyntheticFailure(CANARY)

    async with mcp_over(*stub(raising)) as mcp:
        with caplog.at_level(logging.DEBUG):
            assert await mcp.call("search", NEEDLE, mode=mode) == UNAVAILABLE
    own = [record for record in caplog.records if record.name == "brain.mcp"]
    assert [record.__dict__["fields"] for record in own] == [{"error": "SyntheticFailure"}]
    assert CANARY not in said(caplog)
    assert not [record for record in caplog.records if record.name.startswith("mcp")]


@pytest.mark.parametrize(
    ("status", "content", "headers"),
    [
        (500, b'{"status":"error"}', {}),
        (204, b"", {}),
        (302, b"", {"Location": "/healthz"}),
        (405, b'{"detail":"x"}', {}),
        (413, b'{"detail":"x"}', {}),
        (200, b"\xff", {}),
        (400, CANARY.encode(), {}),
        (404, b"{}", {}),
        (503, b'{"detail":{"text":"' + CANARY.encode() + b'"}}', {}),
        (429, b'{"detail":"rate_limited"}', {}),
    ],
)
async def test_an_answer_nobody_expects_is_unavailable(
    status: int, content: bytes, headers: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    async def answer() -> Response:
        return Response(content, status, headers)

    async with mcp_over(*stub(answer)) as mcp:
        with caplog.at_level(logging.DEBUG):
            assert await mcp.call("search", NEEDLE) == UNAVAILABLE
    assert CANARY not in said(caplog)


@asynccontextmanager
async def no_connection() -> AsyncIterator[Connection]:
    raise SyntheticFailure(CANARY)
    yield


async def leave_during_a_search(w: Bounded, mcp: Mcp, mode: str) -> None:
    """A client over a socket that closes it while the engines have its search."""
    body = message("tools/call", {"name": "search", "arguments": NEEDLE}, mode)
    headers = [*protocol_headers("tools/call", "search", mode), *mcp.bearer()]
    async with listening(mcp.app) as url:
        async with httpx.AsyncClient() as http:
            task = asyncio.create_task(http.post(f"{url}/mcp", json=body, headers=headers))
            await until(lambda: len(w.inside) == 1)
            assert w.factory.open == 1
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        started = time.perf_counter()
        if mode == MODERN:
            await until(lambda: w.factory.open == 0)
            assert time.perf_counter() - started < 1  # not the hold bound, which is 3 s
            return
        await asyncio.sleep(0.5)
        assert w.factory.open == 1  # accepted: the SDK does not cancel in this mode
        await until(lambda: w.factory.open == 0)
        assert time.perf_counter() - started < 3 + 1


@pytest.mark.parametrize("mode_", [MODERN, LEGACY], ids=["modern", "legacy"])
async def test_a_client_that_goes_away_gives_the_connection_back(mode_: str) -> None:
    async with bounded(api_run_timeout_seconds=3) as (w, mcp):
        await leave_during_a_search(w, mcp, mode_)
        w.gate.set()
        assert not (await mcp.call("search", NEEDLE, mode=mode_)).error


async def test_a_pool_that_fails_says_nothing(mode: str, caplog: pytest.LogCaptureFixture) -> None:
    async with bounded() as (w, mcp):
        w.reads.configure(connections=no_connection)
        with caplog.at_level(logging.DEBUG):
            assert await mcp.call("search", NEEDLE, mode=mode) == UNAVAILABLE
        assert CANARY not in said(caplog)
