"""Nothing of a caller or a source is in a log record of any logger, at ``DEBUG`` either (M10-7
criterion 10). Synthetic data only."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import httpx
import pytest

from brain.mcp.server import _quiet_sdk
from tests.api.search_support import SearchWorld, search_world
from tests.mcp.support import (
    LEGACY,
    MODERN,
    Headers,
    Mcp,
    listening,
    mcp_over,
    message,
    protocol_headers,
)
from tests.mcp.test_limits_and_failures import said
from tests.search import code_support as c

pytestmark = pytest.mark.anyio

CANARY = "LEAKCANARYM107"


@asynccontextmanager
async def world() -> AsyncIterator[tuple[SearchWorld, Mcp]]:
    async with (
        search_world() as made,
        mcp_over(made.reads.app, made.reads.fake, made.reads.authenticator) as mcp,
    ):
        source = await made.source()
        await made.page(source, "page", title=f"{CANARY}title")
        text = f"needle {CANARY}text\n".encode()
        await made.repository(source, {"a.py": text}, a=c.chunk(text))
        yield made, mcp


async def test_no_log_record_holds_what_a_caller_sent_or_got(
    mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Over a socket, so that the server's own loggers have their say too."""
    async with world() as (_, mcp), listening(mcp.app) as url:
        token = mcp.token("alice")
        own = [("Authorization", f"Bearer {token}"), ("User-Agent", f"{CANARY}agent")]
        sent = [*own, ("X-Extra", f"{CANARY}header"), ("Cookie", f"{CANARY}cookie")]
        caplog.set_level(logging.DEBUG)

        async def post(content: bytes, headers: Headers) -> httpx.Response:
            async with httpx.AsyncClient() as http:
                return await http.post(f"{url}/mcp", content=content, headers=headers)

        def call(name: str, arguments: dict[str, object]) -> bytes:
            params = {"name": name, "arguments": arguments}
            return json.dumps(message("tools/call", params, mode)).encode()

        wire = protocol_headers("tools/call", "search", mode)
        caplog.clear()
        found = await post(call("search", {"query": f"needle {CANARY}query"}), [*wire, *sent])
        text = found.json()["result"]["content"][0]["text"]
        code, page = sorted(json.loads(text)["results"], key=lambda one: CANARY in one["title"])
        assert page.pop("title") == f"{CANARY}title"
        assert code.pop("content") == f"needle {CANARY}text"
        assert CANARY not in json.dumps([page, code])

        plain = call("search", {"query": "x"})
        tool = protocol_headers("tools/call", f"{CANARY}tool", mode)
        method = protocol_headers(f"{CANARY}method", mode=mode)
        note = {"jsonrpc": "2.0", "method": f"{CANARY}note"}
        for status, body, headers in (
            (200, call("search", {f"{CANARY}field": 1}), [*wire, *sent]),
            (200, call(f"{CANARY}tool", {}), [*tool, *sent]),
            (200, plain, [*wire, *sent, ("X-Brain-Sources", f"{CANARY}source")]),
            (401, plain, [*wire, ("Authorization", f"Bearer {CANARY}token")]),
            (403, plain, [*wire, *sent, ("Origin", f"https://{CANARY}.test")]),
            (400, f'{{"{CANARY}broken'.encode(), [*wire, *sent]),
            (400, json.dumps([f"{CANARY}batch"]).encode(), [*wire, *sent]),
            (None, json.dumps(note).encode(), [*wire, *sent]),
            (None, json.dumps(message(f"{CANARY}method", mode=mode)).encode(), [*method, *sent]),
        ):
            answer = await post(
                body,
                headers,
            )
            assert status in (None, answer.status_code)
            assert status is None or CANARY not in answer.text + str(answer.headers)
    logged = said(caplog)
    assert "/search" in logged  # the read API's own records of its requests are there
    for secret in (CANARY, token, "user/alice"):
        assert secret not in logged, next(line for line in logged.splitlines() if secret in line)


@pytest.fixture
def sdk_level() -> Iterator[None]:
    yield
    _quiet_sdk()


@pytest.mark.usefixtures("sdk_level")
async def test_the_sdks_level_is_raised_for_these_lines(caplog: pytest.LogCaptureFixture) -> None:
    """Why ``_quiet_sdk`` is there: without it, at ``DEBUG``, ``mcp.server.streamable_http`` logs
    "POST body is not a JSON-RPC message" with the validation error, which quotes the body, and
    ``mcp.server._streamable_http_modern`` logs the method name of a notification."""
    async with world() as (_, mcp):
        caplog.set_level(logging.DEBUG)
        logging.getLogger("mcp").setLevel(logging.NOTSET)
        batch = json.dumps([f"{CANARY}batch"]).encode()
        for mode, body in (
            (LEGACY, batch),
            (MODERN, json.dumps({"jsonrpc": "2.0", "method": f"{CANARY}note"}).encode()),
        ):
            await mcp.post(body, [*protocol_headers("x", mode=mode), *mcp.bearer()])
    leaking = {
        record.name
        for record in caplog.records
        if CANARY in logging.Formatter().format(record) and record.name != "asyncio"
    }
    assert leaking == {"mcp.server.streamable_http", "mcp.server._streamable_http_modern"}
    assert {record.levelno for record in caplog.records if record.name in leaking} == {
        logging.DEBUG
    }
