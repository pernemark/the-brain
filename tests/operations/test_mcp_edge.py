"""The edge of ``POST /mcp``, its failures and its silence (``docs/work/M13-15.md`` criteria 4, 9
and 10). Real PostgreSQL, synthetic data."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import socket
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from starlette.types import Message, Receive, Scope, Send

from brain.config import Settings
from brain.core import asgi_edge
from brain.core.asgi_call import Answer
from brain.core.operator_token import OPERATOR_MCP_TOKEN_SECRET, OperatorTokenAuthenticator
from brain.operations import mcp_edge, mcp_server
from brain.operations.operator_access import MCP_NAME
from tests.mcp.support import (
    LEGACY,
    MODERN,
    MODES,
    Headers,
    listening,
    message,
    no_store,
    protocol_headers,
)
from tests.mcp.test_limits_and_failures import said
from tests.operations.console_support import (
    LIST,
    UNKNOWN,
    ActiveConnections,
    add,
    configure,
    directories,
)
from tests.operations.console_write_support import until
from tests.operations.mcp_support import CLIENT, UNAVAILABLE, Server, identities, serving
from tests.operations.support import (
    FORBIDDEN_BODY,
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    AConn,
    operator,
    source,
)

pytestmark = pytest.mark.anyio

BOUND = 320 * 1024
CANARY = "LEAKCANARYM1315"
CALL = {"name": "list_sources", "arguments": {}}


@pytest.fixture(params=MODES, ids=["modern", "legacy"])
def mode(request: pytest.FixtureRequest) -> str:
    return str(request.param)


async def asked(
    app: Any, method: str, headers: Headers, parts: list[Message] | None = None
) -> tuple[int, dict[str, str], bytes]:
    """The answer to a request of these ``parts``, by ASGI alone; after them nothing comes."""
    left = [{"type": "http.request", "body": b"{}"}] if parts is None else list(parts)
    sent: list[Message] = []

    async def receive() -> Message:
        if left:
            return left.pop(0)
        await asyncio.Event().wait()
        raise AssertionError

    async def send(told: Message) -> None:
        sent.append(told)

    scope = {
        **{"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method},
        **{"scheme": "http", "path": "/mcp", "raw_path": b"/mcp", "query_string": b""},
        **{"root_path": "", "client": CLIENT, "server": ("test", 80)},
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers],
    }
    async with asyncio.timeout(20):
        await app(scope, receive, send)
    assert [each["type"] for each in sent].count("http.response.start") == 1
    found = [(key.decode(), value.decode()) for key, value in sent[0]["headers"]]
    assert [value for key, value in found if key == "cache-control"] == ["no-store"]
    return sent[0]["status"], dict(found), b"".join(each.get("body", b"") for each in sent[1:])


# --- criterion 4: the order and the body ----------------------------------------------------------


async def test_the_first_check_that_fails_answers(db_url: str) -> None:
    large: list[Message] = [{"type": "http.request", "body": b"x" * (BOUND + 1)}]
    async with serving(db_url) as server:
        good = [*protocol_headers("tools/list"), *server.bearer()]
        origin = ("Origin", "http://test")
        for method in ("GET", "DELETE", "PUT", "HEAD", "OPTIONS"):
            for headers in ([origin], good):
                status, found, _ = await asked(server.app, method, headers, large)
                assert (status, found["allow"]) == (405, "POST"), method
        for headers in ([origin], [*good, origin], [*good, ("Origin", "")], [("origin", "null")]):
            status, _, body = await asked(server.app, "POST", headers, large)
            assert (status, body) == (403, FORBIDDEN_BODY)
        status, found, body = await asked(server.app, "POST", protocol_headers("x"), large)
        assert (status, body) == (401, UNAUTHORIZED_BODY)
        assert found["www-authenticate"] == "Bearer"
        status, _, body = await asked(server.app, "POST", server.bearer(), large)
        assert (status, body) == (413, b'{"detail":"too_large"}')
        assert server.connections.borrows == 0


async def test_a_foreign_host_opens_nothing_and_closes_nothing(
    db_url: str, aconn: AConn, mode: str
) -> None:
    """The token and the refusal of any ``Origin`` protect."""
    await identities(aconn)
    foreign = ("Host", "synthetic-rebound.example")
    body = json.dumps(message("tools/call", CALL, mode)).encode()
    whole: list[Message] = [{"type": "http.request", "body": body}]
    async with serving(db_url) as server:
        plain = [*protocol_headers("tools/call", "list_sources", mode), foreign]
        assert (await asked(server.app, "POST", plain, whole))[0] == 401
        for own in ([], server.bearer()):
            headers = [*plain, *own, ("Origin", "http://synthetic-rebound.example")]
            assert (await asked(server.app, "POST", headers, whole))[0] == 403
        assert (server.asked, server.connections.borrows) == ([], 0)
        assert (await asked(server.app, "POST", [*plain, *server.bearer()], whole))[0] == 200


@pytest.mark.parametrize("length", ["true", "false", None])
async def test_the_bound_counts_the_bytes_and_not_the_header(
    db_url: str, length: str | None, mode: str
) -> None:
    async with serving(db_url) as server:
        plain = json.dumps(message("tools/list", mode=mode)).encode()
        for more, status in ((0, 200), (1, 413)):
            body = plain + b" " * (BOUND + more - len(plain))
            said_length = {"true": str(len(body)), "false": "2", None: None}[length]
            own = [] if said_length is None else [("Content-Length", said_length)]
            headers = [*protocol_headers("tools/list", mode=mode), *server.bearer(), *own]
            half: list[Message] = [
                {"type": "http.request", "body": body[:1000], "more_body": True},
                {"type": "http.request", "body": body[1000:]},
            ]
            whole: list[Message] = [{"type": "http.request", "body": body}]
            for parts in (whole, half):
                found, _, answer = await asked(server.app, "POST", headers, parts)
                assert found == status, answer[:200]


async def test_a_body_that_never_ends_is_refused_in_time(
    db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with serving(db_url, operator_timeout_seconds=1) as server:
        started = time.monotonic()
        parts: list[Message] = [{"type": "http.request", "body": b"{", "more_body": True}]
        status, _, body = await asked(server.app, "POST", server.bearer(), parts)
        assert (status, body) == (503, UNAVAILABLE_BODY)
        assert 0.9 < time.monotonic() - started < 5
    assert "BodyTimeout" in said(caplog)


async def test_a_client_that_leaves_in_its_body_is_no_error(
    db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with serving(db_url) as server:
        parts: list[Message] = [
            {"type": "http.request", "body": b"{", "more_body": True},
            {"type": "http.disconnect"},
        ]
        assert (await asked(server.app, "POST", server.bearer(), parts))[0] == 503
    assert not [each for each in caplog.records if each.levelno >= logging.WARNING]


@pytest.mark.parametrize("body", [b"", b"{", b'"x"', b"[]", b"\xff", b'{"jsonrpc": "2.0"}'])
async def test_what_is_no_message_is_refused(db_url: str, body: bytes, mode: str) -> None:
    async with serving(db_url) as server:
        headers = [*protocol_headers("tools/list", mode=mode), *server.bearer()]
        answer = await server.post(body, headers)
        assert answer.status_code == 400
        assert no_store(answer)
        batch = json.dumps([message("tools/list", mode=mode)] * 2).encode()
        assert (await server.post(batch, headers)).status_code == 400
        assert server.asked == []


# --- criterion 9: failures ------------------------------------------------------------------------


async def every_tool(server: Server, mode: str) -> None:
    for name, arguments in (
        ("list_sources", {}),
        ("get_source", {"source": "00000000-0000-4000-8000-000000000000"}),
        ("get_metrics", {}),
    ):
        assert await server.call(name, arguments, mode=mode) == UNAVAILABLE, name


async def test_without_the_database_every_tool_is_unavailable(
    db_url: str, tmp_path: Path, mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        away = f"postgresql://{CANARY}:{CANARY}@127.0.0.1:{port}/{CANARY}"
        async with serving(db_url, connections=ActiveConnections(away)) as server:
            await every_tool(server, mode)
            assert (await server.raw("tools/list", mode=mode)).status_code == 200
    assert CANARY not in said(caplog)


async def test_a_query_that_hangs_is_unavailable_in_time(
    db_url: str, aconn: AConn, mode: str
) -> None:
    await identities(aconn)
    async with (
        serving(db_url, operator_timeout_seconds=1) as server,
        await psycopg.AsyncConnection.connect(db_url) as other,
    ):
        await other.execute("LOCK TABLE sources IN ACCESS EXCLUSIVE MODE")
        started = time.monotonic()
        assert await server.call("list_sources", mode=mode) == UNAVAILABLE
        assert 0.9 < time.monotonic() - started < 5
        assert server.connections.active == 0


class SyntheticFailure(Exception):
    pass


async def test_an_app_that_raises_or_answers_with_nonsense_is_unavailable(
    db_url: str, mode: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app inside, as the tool asks it: it raises, says nothing, or says what nobody expects."""
    answer: list[Any] = []

    async def inner(*args: Any, **kwargs: Any) -> Any:
        if isinstance(answer[0], Exception):
            raise answer[0]
        status, body = answer
        return Answer(status, [], body)

    monkeypatch.setattr(mcp_server, "request", inner)
    async with serving(db_url) as server:
        for answer[:] in (
            [SyntheticFailure(CANARY)],
            [500, CANARY.encode()],
            [503, CANARY.encode()],
            [302, CANARY.encode()],
            [201, CANARY.encode()],
            [400, CANARY.encode()],
            [429, CANARY.encode()],
            [200, b"\xff" + CANARY.encode()],
            [200, CANARY.encode()],
            [200, json.dumps({"sources": [{"name": CANARY}]}).encode()],
        ):
            assert await server.call("list_sources", mode=mode) == UNAVAILABLE, answer
        for status in (404, 409, 413, 422):
            answer[:] = [status, b"the route's"]
            told = await server.call("list_sources", mode=mode)
            assert (told.text, told.error) == ("the route's", True)
    logged = said(caplog)
    assert "SyntheticFailure" in logged
    assert CANARY not in logged


@pytest.mark.parametrize("one", [MODERN, LEGACY])
async def test_a_client_that_goes_away_gives_the_connection_back(
    db_url: str, aconn: AConn, one: str, caplog: pytest.LogCaptureFixture
) -> None:
    """At once in the newest protocol version. The SDK does not cancel in the older mode, where the
    route's own bound ends the call (``docs/work/M10-7.md`` decision 7)."""
    caplog.set_level(logging.INFO)
    await identities(aconn)
    bound = 30 if one == MODERN else 2
    async with (
        serving(db_url, operator_timeout_seconds=bound) as server,
        listening(server.app) as url,
        await psycopg.AsyncConnection.connect(db_url) as other,
    ):
        await other.execute("LOCK TABLE sources IN ACCESS EXCLUSIVE MODE")
        headers = [*protocol_headers("tools/call", "list_sources", one), *server.bearer()]
        async with httpx.AsyncClient(base_url=url) as http:
            body = message("tools/call", CALL, one)
            waiting = asyncio.create_task(http.post("/mcp", json=body, headers=headers))
            await until(lambda: server.connections.active == 1)
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
        started = time.monotonic()
        await until(lambda: server.connections.active == 0)
        assert time.monotonic() - started < 5
        await other.rollback()
        assert not (await server.call("list_sources")).error
    outcomes = [record.__dict__["fields"] for record in caplog.records if "tool call" in record.msg]
    ended = "cancelled" if one == MODERN else "unavailable"
    assert [each["outcome"] for each in outcomes] == [ended, "ok"]


class Unread:
    """One call whose client sends its whole request and then does not read the answer."""

    def __init__(self, server: Server) -> None:
        self.answered = asyncio.Event()
        self.reads = asyncio.Event()
        self.task = asyncio.create_task(self._ask(server))

    async def _ask(self, server: Server) -> None:
        params = {"name": "list_sources", "arguments": {}}
        whole = json.dumps(message("tools/call", params)).encode()
        headers = [*protocol_headers("tools/call", "list_sources"), *server.bearer()]
        body = iter([{"type": "http.request", "body": whole, "more_body": False}])

        async def receive() -> Message:
            for part in body:
                return part
            await asyncio.Event().wait()  # it stays, and says nothing more
            raise AssertionError

        async def send(told: Message) -> None:
            if told["type"] == "http.response.body":
                self.answered.set()
                await self.reads.wait()

        scope = {
            **{"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1"},
            **{"method": "POST", "scheme": "http", "path": "/mcp", "raw_path": b"/mcp"},
            **{"query_string": b"", "root_path": "", "client": CLIENT, "server": ("test", 80)},
            "headers": [(key.lower().encode(), value.encode()) for key, value in headers],
        }
        await server.app(scope, receive, send)


async def test_answers_that_nobody_reads_hold_their_places(db_url: str, aconn: AConn) -> None:
    """The limits of the tools rest on it (``docs/work/M13-17.md``, the first amendment, point 4):
    a place is free at the end of an answer, not after the body of its request."""
    await identities(aconn)
    async with serving(db_url) as server:
        clients = []
        for _ in range(mcp_edge.AT_ONCE):
            clients.append(Unread(server))
            await clients[-1].answered.wait()
        assert server.connections.active == 0
        for _ in range(2):
            response = await server.raw_call("list_sources")
            assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        clients[0].reads.set()
        await clients[0].task
        assert not (await server.call("list_sources")).error
        for each in clients[1:]:
            each.reads.set()
            await each.task


def behind_the_edge(app: Any, server: Server) -> mcp_edge.Edge:
    """The edge alone, without the console's app around it, and ``app`` in place of the SDK's."""
    return mcp_edge.Edge(app, server.app.router.routes[-1].app._reads)


async def served(app: Any, server: Server, sent: list[Message]) -> None:
    async def receive() -> Message:
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(told: Message) -> None:
        sent.append(told)

    token = server.token().encode()
    scope = {"type": "http", "headers": [(b"authorization", b"Bearer " + token)]}
    await behind_the_edge(app, server)(scope, receive, send)


async def test_the_edge_itself_lets_no_answer_be_stored(db_url: str) -> None:
    """The app around it sets the header too; ``asked`` counts it on every answer."""

    async def refusing(scope: Scope, receive: Receive, send: Send) -> None:
        asgi_edge.refuse_request(scope, 403)
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def plain(scope: Scope, receive: Receive, send: Send) -> None:
        kept = [(b"Cache-Control", b"public")]
        await send({"type": "http.response.start", "status": 200, "headers": kept})

    large: list[Message] = [{"type": "http.request", "body": b"x" * (BOUND + 1)}]
    async with serving(db_url, operator_timeout_seconds=1) as server:
        edge, own = behind_the_edge(plain, server), server.bearer()
        assert (await asked(edge, "POST", own))[0] == 200
        assert (await asked(edge, "POST", [*own, ("Origin", "x")]))[0] == 403
        assert (await asked(edge, "POST", []))[0] == 401
        assert (await asked(edge, "POST", own, large))[0] == 413
        assert (await asked(edge, "POST", own, []))[0] == 503
        assert (await asked(behind_the_edge(refusing, server), "POST", own))[0] == 403


async def test_an_app_that_raises_after_its_answer_has_started_gets_no_second_one(
    db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def late(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise SyntheticFailure(CANARY)

    async def early(scope: Scope, receive: Receive, send: Send) -> None:
        raise SyntheticFailure(CANARY)

    async with serving(db_url) as server:
        for app, status in ((late, 200), (early, 503)):
            sent: list[Message] = []
            await served(app, server, sent)
            starts = [each["status"] for each in sent if each["type"] == "http.response.start"]
            assert starts == [status]
    assert said(caplog).count("SyntheticFailure") == 2
    assert CANARY not in said(caplog)


@pytest.mark.parametrize("lost", ["a copy", "never wrapped", "started"])
async def test_a_refusal_that_is_lost_gives_nothing_of_the_refused_request(
    db_url: str,
    aconn: AConn,
    lost: str,
    mode: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The three ways of decision 5, each made by a change of the code around it: the client gets
    ``unavailable``, and the log says what happened."""
    await add(aconn, CANARY)
    await operator(aconn, MCP_NAME, enabled=False)
    real = asgi_edge.refuse_request

    def noted_in_a_copy(scope: Scope, status: int) -> None:
        real(dict(scope), status)

    def not_wrapped(scope: Scope, send: Send, answer: Any) -> Send:
        return send

    def started(scope: Scope, send: Send, answer: Any) -> Send:
        async def nowhere(told: Message) -> None: ...

        wrapped = asgi_edge.unless_refused(scope, nowhere, answer)
        start = wrapped({"type": "http.response.start", "status": 200, "headers": []})
        with pytest.raises(StopIteration):
            start.send(None)  # type: ignore[attr-defined]
        return send

    if lost == "a copy":
        monkeypatch.setattr(mcp_server, "refuse_request", noted_in_a_copy)
    else:
        instead = not_wrapped if lost == "never wrapped" else started
        monkeypatch.setattr(mcp_edge, "unless_refused", instead)
    async with serving(db_url) as server:
        assert await server.call("list_sources", mode=mode) == UNAVAILABLE
        assert [each.path for each in server.asked] == [LIST]
    assert "RefusalLost" in said(caplog)
    assert CANARY not in said(caplog)


@pytest.mark.parametrize("status", [401, 403])
async def test_after_a_refusal_the_text_of_the_tool_holds_nothing_of_the_answer(
    db_url: str, mode: str, status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 5: also where the note of the refusal would be lost without a sign."""

    async def inner(*args: Any, **kwargs: Any) -> Any:
        return Answer(status, [], CANARY.encode())

    monkeypatch.setattr(mcp_server, "request", inner)
    monkeypatch.setattr(mcp_server, "refuse_request", lambda *args: None)
    async with serving(db_url) as server:
        assert await server.call("list_sources", mode=mode) == UNAVAILABLE


# --- criterion 10: quiet --------------------------------------------------------------------------


@pytest.fixture
def quiet_sdk() -> Iterator[None]:
    yield
    mcp_server._quiet_sdk()


async def test_no_log_record_holds_what_a_client_sent_or_got(
    db_url: str,
    aconn: AConn,
    tmp_path: Path,
    mode: str,
    caplog: pytest.LogCaptureFixture,
    quiet_sdk: None,
) -> None:
    """Over a socket and with real token files, at ``DEBUG``."""
    await identities(aconn)
    await operator(aconn, "operator")
    source_id = await source(aconn, "web", f"{CANARY}name", config={"note": f"{CANARY}note"})
    await configure(aconn, source_id, {"note": f"{CANARY}note", "k": 1})
    changes = directories(tmp_path)
    tokens = [f"{CANARY}{kind}{secrets.token_hex(16)}" for kind in ("console", "mcp")]
    for name, token in zip(("operator_token", "operator_mcp_token"), tokens, strict=True):
        (changes["secrets_dir"] / name).write_text(token)
    used = Settings(secrets_dir=changes["secrets_dir"])
    second = OperatorTokenAuthenticator(used, secret=OPERATOR_MCP_TOKEN_SECRET, name=MCP_NAME)
    async with (
        serving(
            db_url,
            authenticator=OperatorTokenAuthenticator(used),
            mcp_authenticator=second,
            operator_identities=["operator", MCP_NAME],
            **changes,
        ) as server,
        listening(server.app) as url,
        httpx.AsyncClient(base_url=url) as http,
    ):
        caplog.set_level(logging.DEBUG)
        logging.getLogger("mcp").setLevel(logging.NOTSET)
        mcp_server._quiet_sdk()
        own = [("Authorization", f"Bearer {tokens[1]}"), ("User-Agent", f"{CANARY}agent")]
        caplog.clear()

        async def call(name: str, arguments: Any, *more: tuple[str, str]) -> httpx.Response:
            headers = [*protocol_headers("tools/call", name, mode), *own, *more]
            body = message("tools/call", {"name": name, "arguments": arguments}, mode)
            return await http.post("/mcp", json=body, headers=headers)

        assert f"{CANARY}name" in (await call("list_sources", {})).text
        assert f"{CANARY}note" in (await call("get_source", {"source": str(source_id)})).text
        for name, arguments in (
            ("list_sources", {"after": f"{CANARY}after"}),
            ("list_sources", {f"{CANARY}field": 1}),
            ("get_source", {"source": f"{CANARY}id"}),
            ("get_metrics", {"names": [f"{CANARY}family"]}),
            (f"{CANARY}tool", {}),
        ):
            assert CANARY not in (await call(name, arguments)).text
        for token in (tokens[0], f"{CANARY}wrong"):
            headers = [("Authorization", f"Bearer {token}"), *protocol_headers("tools/list")]
            answer = await http.post("/mcp", content=CANARY.encode(), headers=headers)
            assert (answer.status_code, CANARY in answer.text) == (401, False)
        assert "error" not in (await call("list_sources", {}, ("Host", f"{CANARY}host"))).json()
        origin = ("Origin", f"http://{CANARY}origin")
        assert (await call("list_sources", {}, origin)).status_code == 403
        method = protocol_headers(f"{CANARY}method", mode=mode)
        for body in (f'{{"{CANARY}broken', json.dumps([f"{CANARY}batch"])):
            answer = await http.post("/mcp", content=body.encode(), headers=[*method, *own])
            assert (answer.status_code, CANARY in answer.text) == (400, False)
        for body in (
            json.dumps(message(f"{CANARY}method", mode=mode)),
            json.dumps({"jsonrpc": "2.0", "method": f"{CANARY}note"}),
        ):
            await http.post("/mcp", content=body.encode(), headers=[*method, *own])

        def broken(*args: Any, **kwargs: Any) -> Any:
            raise SyntheticFailure(f"{CANARY}message")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(mcp_server, "app_call", broken)
            assert "unavailable" in (await call("list_sources", {})).text
    logged = said(caplog)
    assert "SyntheticFailure" in logged
    assert "/api/sources" in logged
    assert CANARY not in logged, next(line for line in logged.splitlines() if CANARY in line)


async def test_each_call_has_one_record(
    db_url: str, aconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    await identities(aconn)
    async with serving(db_url) as server:
        caplog.set_level(logging.INFO)
        await server.call("list_sources")
        await server.call("list_sources", {"limit": 0})
        await server.call("get_source", {"source": UNKNOWN})
        await server.call(f"{CANARY}tool")
        await operator(aconn, MCP_NAME, enabled=False)
        await server.raw_call("get_metrics")
        await server.raw("tools/list")
    found = [record.__dict__["fields"] for record in caplog.records if record.msg == "tool call"]
    assert found == [
        {"channel": "mcp", "tool": tool, "outcome": outcome, **about}
        for tool, outcome, about in (
            ("list_sources", "ok", {}),
            ("list_sources", "invalid", {}),
            ("get_source", "error", {"source_id": UNKNOWN}),
            ("unknown", "unknown_tool", {}),
            ("get_metrics", "refused", {}),
        )
    ]
