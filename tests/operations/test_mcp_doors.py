"""The two doors of the operator app and who is let through which (``docs/work/M13-15.md`` criteria
2 and 3). Real PostgreSQL and real token files, synthetic data."""

from __future__ import annotations

import json
import logging
import secrets
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from starlette.types import Message, Receive, Scope, Send

from brain.config import Settings
from brain.core import operator_token
from brain.core.asgi_call import OPERATOR_DOOR, request
from brain.core.identity import AuthenticationUndecided, Caller
from brain.core.operator_token import OPERATOR_MCP_TOKEN_SECRET, OperatorTokenAuthenticator
from brain.operations import console_body_policy as rules
from brain.operations import operator_door
from brain.operations import operator_tools_policy as tools_policy
from brain.operations.app import create_operator_app
from brain.operations.console_write_routes import ConsoleWriteRoutes
from brain.operations.operator_access import MCP_NAME
from brain.testing.fake_identity import FakeAuthenticator
from tests.core.operator_request_support import put
from tests.mcp.support import MODES, Headers, no_store, protocol_headers
from tests.operations.console_support import LIST, UNKNOWN, add, directories
from tests.operations.console_write_support import Bench
from tests.operations.fact_support import ROUTES
from tests.operations.mcp_support import CLIENT, UNAVAILABLE, Server, identities, serving
from tests.operations.support import (
    FORBIDDEN_BODY,
    HOUR,
    OPERATOR,
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    AConn,
    operator,
)
from tests.operations.test_operator_parity import without_planned

pytestmark = pytest.mark.anyio

ASKED = ("initialize", "tools/list", "tools/call")
CANARY = "canary-source-name"


@pytest.fixture(params=MODES, ids=["modern", "legacy"])
def mode(request: pytest.FixtureRequest) -> str:
    return str(request.param)


class Always:
    """An authenticator that takes any token for ``name``."""

    def __init__(self, server: list[Server], name: str) -> None:
        self.server = server
        self.name = name

    async def authenticate(self, credentials: str) -> Any:
        fake = self.server[0].mcp_fake
        return await fake.authenticate(self.server[0].token(self.name))


def params_of(method: str) -> dict[str, Any]:
    if method == "tools/call":
        return {"name": "list_sources", "arguments": {}}
    if method == "initialize":
        client = {"name": "test", "version": "0"}
        return {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": client}
    return {}


async def unread(app: Any, headers: Headers, method: str, mode: str) -> tuple[int, bytes, Any]:
    """The answer to a request whose body, once asked for, is an error of the test."""
    sent: list[Message] = []

    async def receive() -> Message:
        raise AssertionError("the body was read")

    async def send(told: Message) -> None:
        sent.append(told)

    name = "list_sources" if method == "tools/call" else None
    raw = [*protocol_headers(method, name, mode), *headers]
    scope = {
        **{"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1"},
        **{"method": "POST", "scheme": "http", "path": "/mcp", "raw_path": b"/mcp"},
        **{"query_string": b"", "root_path": "", "client": CLIENT, "server": ("test", 80)},
        "headers": [(key.lower().encode(), value.encode()) for key, value in raw],
    }
    await app(scope, receive, send)
    body = b"".join(each.get("body", b"") for each in sent[1:])
    return sent[0]["status"], body, dict(sent[0]["headers"])


# --- criterion 2: two doors -----------------------------------------------------------------------


async def test_neither_token_opens_the_other_door(db_url: str, aconn: AConn, mode: str) -> None:
    await identities(aconn)
    await add(aconn, CANARY)
    async with serving(db_url) as server:
        console, mcp = server.console.token(), server.token()
        for method in ASKED:
            own = [("Authorization", f"Bearer {console}")]
            answer = await server.raw(method, params_of(method), own, mode=mode)
            assert (answer.status_code, answer.content) == (401, UNAUTHORIZED_BODY)
        assert server.connections.borrows == 0
        for path in (LIST, f"{LIST}/{UNKNOWN}", "/metrics"):
            refused = await server.console.get(path, mcp)
            assert (refused.status_code, refused.content) == (401, UNAUTHORIZED_BODY)
        assert server.connections.borrows == 0
        assert (await server.console.get(LIST, console)).status_code == 200
        assert CANARY in (await server.call("list_sources", mode=mode)).text


@pytest.mark.parametrize("name", [OPERATOR, "operator"])
async def test_another_name_does_not_fit_this_door(db_url: str, aconn: AConn, name: str) -> None:
    """An authenticator that answers for this door with the console's name."""
    await operator(aconn, name)
    made: list[Server] = []
    listed = [OPERATOR, "operator", MCP_NAME]
    door = Always(made, name)
    async with serving(db_url, mcp_authenticator=door, operator_identities=listed) as server:
        made.append(server)
        for method in ASKED:
            answer = await server.raw(method, params_of(method))
            assert (answer.status_code, answer.content) == (403, FORBIDDEN_BODY)
        assert server.connections.borrows == 0


async def test_the_name_of_this_door_does_not_fit_the_console(db_url: str, aconn: AConn) -> None:
    await identities(aconn)
    made: list[Server] = []
    async with serving(db_url, authenticator=Always(made, MCP_NAME)) as server:
        made.append(server)
        for path in (LIST, f"{LIST}/{UNKNOWN}", "/metrics"):
            refused = await server.console.get(path)
            assert (refused.status_code, refused.content) == (403, FORBIDDEN_BODY)
        assert server.connections.borrows == 0


async def test_nothing_that_a_client_sends_is_the_key(db_url: str, aconn: AConn) -> None:
    """Neither to come in with the other token, nor to be refused with one's own."""
    await identities(aconn)
    keys = (OPERATOR_DOOR, OPERATOR_DOOR.replace("_", "-"), "door", "x-operator-door")
    async with serving(db_url) as server:
        for value in ("mcp", "console"):
            sent = [(key, value) for key in keys]
            transport = httpx.ASGITransport(server.app, client=CLIENT)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                for token, status in ((server.token(), 401), (server.console.token(), 200)):
                    headers = [("Authorization", f"Bearer {token}"), *sent]
                    query = "&".join(f"{key}={value}" for key in keys)
                    answer = await http.get(f"{LIST}?{query}", headers=headers)
                    assert answer.status_code == status
                    body = {**dict(sent), "scope": dict(sent)}
                    answer = await http.request("GET", LIST, headers=headers, json=body)
                    assert answer.status_code == status
                    answer = await http.get(f"{LIST}/{OPERATOR_DOOR}={value}", headers=headers)
                    assert answer.status_code == (404 if status == 200 else 401)
            for token, status in ((server.token(), 200), (server.console.token(), 401)):
                own = [("Authorization", f"Bearer {token}"), *sent]
                meta = {"name": "list_sources", "arguments": {}, "_meta": dict(sent)}
                assert (await server.raw("tools/call", meta, own)).status_code == status


ACTIONS = {
    rules.ADD: ("POST", ""),
    rules.CHECK: ("POST", "/check"),
    rules.EDIT: ("PUT", "/{id}"),
    rules.CREDENTIAL: ("PUT", "/{id}/credentials/token"),
    rules.APPROVE: ("POST", "/{id}/approve"),
    rules.UNAPPROVE: ("POST", "/{id}/unapprove"),
    rules.TEST: ("POST", "/{id}/test"),
    rules.ENABLE: ("POST", "/{id}/enable"),
    rules.DISABLE: ("POST", "/{id}/disable"),
    rules.SYNC: ("POST", "/{id}/sync"),
    rules.REMOVE: ("DELETE", "/{id}"),
}
REQUESTS = "/api/requests"
IDENTITIES, IDENTITY = "/api/identities", "/api/identity"
CLOSED = {rules.CREDENTIAL, rules.APPROVE, rules.TEST, rules.ENABLE, rules.REMOVE}
"""What only a person does (``docs/work/M13-17.md`` decision 1)."""


async def test_through_this_door_only_what_a_tool_is_for(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every route and method of the app and every action, with the token that this door takes."""
    keys: set[str] = set()
    real = ConsoleWriteRoutes.__init__

    def noted(self: ConsoleWriteRoutes, *args: Any) -> None:
        real(self, *args)
        keys.update(self.operations)

    monkeypatch.setattr(ConsoleWriteRoutes, "__init__", noted)
    await identities(bench.conn)
    source = await bench.ready(on=True)
    draft = await bench.add("draft")
    async with serving(bench.url, **bench.changes) as server:
        assert set(ACTIONS) == keys
        read: list[str] = []

        async def through(method: str, path: str, body: bytes = b"") -> tuple[int, bytes]:
            async def app(scope: Scope, receive: Receive, send: Send) -> None:
                async def noting() -> Message:
                    read.append(f"{method} {path}")
                    return await receive()

                await server.app(scope, noting, send)

            sent = [(b"authorization", f"Bearer {server.token()}".encode())]
            made = await request(app, method, path, (), sent, None, body=body, door="mcp")
            return made.status, made.body

        ids = (source["id"], draft["id"])
        number = await put(bench.conn, "done")
        reads = ("/metrics", REQUESTS, f"{REQUESTS}/{number}")
        for path in (LIST, *(f"{LIST}/{each}" for each in ids), *reads):
            assert (await through("GET", path))[0] == 200, path
        needs = {ROUTES[each] for each in ("list_collections", "get_collection", "get_operator")}
        for path in ROUTES.values():  # 422 is the route's own: the door let it through
            assert (await through("GET", path))[0] == (422 if path in needs else 200), path
        assert (await through("GET", IDENTITIES))[0] == 200  # M12-85
        assert (await through("GET", IDENTITY))[0] == 422  # it needs a name

        before, borrowed = await bench.everything(), server.connections.borrows
        files = bench.files()
        read.clear()
        asked = {
            name: [(method, LIST + path.format(id=each)) for each in ids]
            for name, (method, path) in ACTIONS.items()
        }
        refused = [each for name in CLOSED for each in asked[name]]
        opened = {each for name in ACTIONS.keys() - CLOSED for each in asked[name]}
        assert len(opened) == 1 + 1 + 4 * 2  # two of them name no source
        opened |= {("POST", REQUESTS), ("POST", f"{REQUESTS}/{number}/withdraw")}
        opened |= {("POST", f"{IDENTITY}/disable")}
        opened |= {("PUT", f"{IDENTITY}/sources"), ("PUT", f"{IDENTITY}/principals")}
        below = ("", "/confirm", "/reject", "/withdraw/more", "/withdraw/")
        refused += [("POST", f"{REQUESTS}/{number}{each}") for each in below]
        refused += [("POST", f"{REQUESTS}/"), ("POST", f"{REQUESTS}//withdraw/x")]
        paths = [str(getattr(route, "path", "")) for route in server.app.routes]
        assert "/mcp" in paths
        for path in {*paths, "/nope", f"{LIST}/{ids[0]}/nope", "/static/console.js", "/api"}:
            shown = path.replace("{source_id:operator_rest}", ids[0])
            shown = shown.replace("{name:operator_rest}", "console.js")
            shown = shown.replace("{number:operator_rest}", str(number))
            for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"):
                allowed = method == "GET" and (
                    shown.startswith((LIST, REQUESTS, "/metrics"))
                    or shown in (*ROUTES.values(), IDENTITIES, IDENTITY)
                )
                if not allowed and (method, shown) not in opened:
                    refused.append((method, shown))
        assert len(refused) > 60
        for method, path in refused:
            body = json.dumps(bench.definition("new")).encode()
            assert await through(method, path, body) == (403, FORBIDDEN_BODY), (method, path)
        assert read == []
        assert server.connections.borrows == borrowed
        assert await bench.everything() == before
        assert bench.files() == files
        for method, path in sorted(opened):  # the control: these are let through, to the body
            assert (await through(method, path, b"no JSON"))[0] == 422, (method, path)
        assert set(read) == {f"{method} {path}" for method, path in opened}
        assert await bench.everything() == before


async def test_what_a_tool_only_asks_for_stays_closed_when_the_tool_is_there(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The table as it is once no use is ``planned`` any more."""
    monkeypatch.setattr(tools_policy, "_ROUTES", without_planned())
    monkeypatch.setattr(operator_door, "_SERVED", tools_policy.served_routes())
    await identities(bench.conn)
    source = await bench.ready(on=True)
    before = await bench.everything()
    async with serving(bench.url, **bench.changes) as server:
        reads: list[str] = []

        async def through(action: str, body: bytes) -> int:
            async def app(scope: Scope, receive: Receive, send: Send) -> None:
                async def noting() -> Message:
                    reads.append(action)
                    return await receive()

                await server.app(scope, noting, send)

            method, path = ACTIONS[action]
            sent = [(b"authorization", f"Bearer {server.token()}".encode())]
            where = LIST + path.format(id=source["id"])
            made = await request(app, method, where, (), sent, None, body=body, door="mcp")
            return made.status

        for action in (rules.TEST, rules.APPROVE, rules.ENABLE, rules.CREDENTIAL, rules.REMOVE):
            assert await through(action, b"{}") == 403, action
        assert (reads, server.connections.borrows) == ([], 0)
        for action in (rules.ADD, rules.EDIT):  # the control: these are open, and the body is bad
            assert await through(action, b"{}") == 422, action
        assert set(reads) == {rules.ADD, rules.EDIT}
    assert await bench.everything() == before


async def test_the_log_names_the_door_and_the_route_of_a_refusal(
    db_url: str, aconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    """Constants of the code, never what was sent."""
    await identities(aconn)
    await operator(aconn, MCP_NAME, enabled=False)
    async with serving(db_url) as server:
        caplog.set_level(logging.INFO)

        def told(text: str) -> list[dict[str, Any]]:
            found = [each.__dict__["fields"] for each in caplog.records if each.msg == text]
            return found

        async def refused(door: str, headers: Headers) -> list[dict[str, Any]]:
            caplog.clear()
            if door == "mcp":
                await server.raw_call("list_sources", None, headers)
            else:
                transport = httpx.ASGITransport(server.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                    await http.get(LIST, headers=headers)
            return told("operator refused")

        for door, token in (
            ("console", server.token()),
            ("mcp", server.console.token()),
            ("mcp", CANARY),
            ("console", CANARY),
        ):
            own = [("Authorization", f"Bearer {token}")]
            assert await refused(door, own) == [{"status": 401, "door": door}]
        assert await refused("mcp", server.bearer()) == [{"status": 403, "door": "mcp"}]
        person = server.token("somebody", "user")
        own = [("Authorization", f"Bearer {person}")]
        assert await refused("mcp", own) == [{"status": 403, "door": "mcp"}]

        caplog.clear()
        transport = httpx.ASGITransport(server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            await http.post(f"/mcp?{CANARY}", headers=[("Origin", CANARY)])
            await http.get(f"/mcp?{CANARY}")
            await http.post(f"/mcp/{CANARY}")
        assert told("request") == [
            {"route": "/mcp", "status": 403},
            {"route": "/mcp", "status": 405},
            {"route": "<unmatched>", "status": 404},
        ]
        assert CANARY not in str([each.__dict__ for each in caplog.records if "brain" in each.name])


@pytest.mark.parametrize("door", ["", "MCP", "x", "consol"])
async def test_an_unknown_door_is_nobodys(db_url: str, aconn: AConn, door: str) -> None:
    await identities(aconn)
    async with serving(db_url) as server:
        for token in (server.token(), server.console.token()):
            sent = [(b"authorization", f"Bearer {token}".encode())]
            made = await request(server.app, "GET", LIST, (), sent, None, door=door)
            assert (made.status, made.body) == (401, UNAUTHORIZED_BODY)
            made = await request(server.app, "POST", LIST, (), sent, None, door=door)
            assert (made.status, made.body) == (401, UNAUTHORIZED_BODY)
            made = await request(server.app, "DELETE", f"{LIST}/x", (), sent, None, door=door)
            assert (made.status, made.body) == (403, FORBIDDEN_BODY)


async def test_without_its_authenticator_or_the_console_the_path_is_unknown() -> None:
    """Criterion 5; that no SDK is imported then is in ``tests/worker/test_console_mcp.py``."""
    fake = FakeAuthenticator()
    token = [("Authorization", f"Bearer {fake.issue('service', MCP_NAME, HOUR)}")]
    listed = Settings(operator_identities=[MCP_NAME])
    for given, status in (
        ({"connector_types": ["web"]}, 404),
        ({"mcp_authenticator": fake}, 404),
        ({"connector_types": ["web"], "mcp_authenticator": fake}, 401),
    ):
        app = create_operator_app(listed, authenticator=fake, **given)
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            own = [] if status == 401 else token
            assert (await http.post("/mcp", json={}, headers=own)).status_code == status


# --- criterion 3: refused -------------------------------------------------------------------------


class Files:
    """The two token files, and the app over them."""

    def __init__(self, base: Path) -> None:
        self.changes = directories(base)
        self.console = self.changes["secrets_dir"] / "operator_token"
        self.mcp = self.changes["secrets_dir"] / "operator_mcp_token"
        self.console_token, self.mcp_token = secrets.token_hex(32), secrets.token_hex(32)
        self.console.write_text(self.console_token)
        self.mcp.write_text(self.mcp_token)

    @asynccontextmanager
    async def serving(self, url: str, **changes: Any) -> AsyncIterator[Server]:
        used = Settings(secrets_dir=self.changes["secrets_dir"])
        first = OperatorTokenAuthenticator(used)
        second = OperatorTokenAuthenticator(used, secret=OPERATOR_MCP_TOKEN_SECRET, name=MCP_NAME)
        listed = changes.pop("listed", ["operator", MCP_NAME])
        async with serving(
            url,
            authenticator=first,
            mcp_authenticator=second,
            operator_identities=listed,
            **{**self.changes, **changes},
        ) as server:
            yield server


@pytest.fixture
def files(tmp_path: Path) -> Files:
    return Files(tmp_path)


def bearer(token: str) -> Headers:
    return [("Authorization", f"Bearer {token}")]


async def assert_refused(server: Server, headers: Headers, status: int, mode: str) -> None:
    """The fixed refusal of every kind of request, before a byte of its body is read."""
    expected = {401: UNAUTHORIZED_BODY, 403: FORBIDDEN_BODY, 503: UNAVAILABLE_BODY}[status]
    for method in ASKED:
        found, body, sent = await unread(server.app, headers, method, mode)
        assert (found, body) == (status, expected), method
        assert sent[b"cache-control"] == b"no-store"
        assert (sent.get(b"www-authenticate") == b"Bearer") == (status == 401)


def unusable() -> dict[str, Callable[[Files], object]]:
    def as_directory(files: Files) -> None:
        files.console.unlink()
        files.console.mkdir()

    return {
        "no file": lambda files: files.mcp.unlink(),
        "malformed": lambda files: files.mcp.write_text("short"),
        "both the same": lambda files: files.console.write_text(files.mcp_token + "\n"),
        "the console's cannot be read": as_directory,
        "rotated": lambda files: files.mcp.write_text(secrets.token_hex(32)),
    }


@pytest.mark.parametrize("change", unusable().values(), ids=unusable().keys())
async def test_a_file_that_cannot_be_used_refuses_everything(
    db_url: str, aconn: AConn, files: Files, change: Callable[[Files], object], mode: str
) -> None:
    await identities(aconn)
    async with files.serving(db_url) as server:
        assert not (await server.call("list_sources", None, bearer(files.mcp_token))).error
        borrowed = server.connections.borrows
        change(files)
        await assert_refused(server, bearer(files.mcp_token), 401, mode)
        assert server.connections.borrows == borrowed


async def test_both_files_the_same_leaves_the_console_at_work(
    db_url: str, aconn: AConn, files: Files, mode: str
) -> None:
    await operator(aconn, "operator")
    await operator(aconn, MCP_NAME)
    files.mcp.write_text(files.console_token)
    async with files.serving(db_url) as server:
        await assert_refused(server, bearer(files.console_token), 401, mode)
        assert (await server.console.get(LIST, files.console_token)).status_code == 200


async def test_a_file_that_hangs_refuses_and_the_console_works(
    db_url: str, aconn: AConn, files: Files, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    await operator(aconn, "operator")
    release, real = threading.Event(), Path.read_bytes

    def read(path: Path) -> bytes:
        if path == files.mcp:
            assert release.wait(30)
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(operator_token, "read_timeout_seconds", 0.1)
    try:
        async with files.serving(db_url) as server:
            for token in (files.mcp_token, "wrong" * 8):  # the same for a good and a wrong one
                await assert_refused(server, bearer(token), 503, mode)
            assert server.connections.borrows == 0
            monkeypatch.setattr(operator_token, "read_timeout_seconds", 4.0)
            assert (await server.console.get(LIST, files.console_token)).status_code == 200
    finally:
        release.set()


async def test_a_tool_whose_own_check_meets_a_slow_read_is_unavailable(
    db_url: str, aconn: AConn, mode: str
) -> None:
    """The edge let the request in; the check inside the tool's call is another one (M12-103)."""
    await identities(aconn)
    source_id = await add(aconn, "synthetic-on", enabled=True)
    slow = SlowInside()
    async with serving(db_url, mcp_authenticator=slow) as server:
        for tool, arguments in (
            ("list_sources", {}),
            ("disable_source", {"source": str(source_id)}),
        ):
            slow.asked = 0
            answer = await server.call(tool, arguments, bearer("a" * 40), mode=mode)
            assert (answer, slow.asked) == (UNAVAILABLE, 2), tool
    cursor = await aconn.execute("SELECT enabled FROM sources WHERE id = %s", (source_id,))
    assert await cursor.fetchone() == (True,)


class SlowInside:
    """Knows its operator at the edge, and cannot tell at the second question of a request."""

    asked = 0

    async def authenticate(self, credentials: str) -> Caller:
        self.asked += 1
        if self.asked == 2:
            raise AuthenticationUndecided("authentication failed")
        return Caller("service", MCP_NAME, datetime.now(UTC) + HOUR)


async def test_no_right_credentials_are_refused(
    db_url: str, aconn: AConn, files: Files, mode: str
) -> None:
    await identities(aconn)
    good = files.mcp_token
    async with files.serving(db_url) as server:
        refused: list[Headers] = [
            [],
            [*bearer(good), *bearer(good)],
            [("Authorization", f"Basic {good}")],
            [("Authorization", good)],
            [("Authorization", "Bearer ")],
            bearer(good + "x"),
            bearer(good.upper()),
            bearer(files.console_token),
            [("X-Authorization", f"Bearer {good}")],
        ]
        for headers in refused:
            await assert_refused(server, headers, 401, mode)
        assert server.connections.borrows == 0


async def test_a_name_that_is_not_listed_is_refused_everything(
    db_url: str, aconn: AConn, files: Files, mode: str
) -> None:
    await identities(aconn)
    async with files.serving(db_url, listed=["operator"]) as server:
        await assert_refused(server, bearer(files.mcp_token), 403, mode)
        assert server.connections.borrows == 0


async def test_an_identity_that_is_unknown_or_disabled_is_refused_each_call(
    db_url: str, aconn: AConn, mode: str
) -> None:
    """``initialize`` and ``tools/list`` do not look at the catalog, and say nothing of it."""
    source = await add(aconn, CANARY)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("list_sources", {}),
        ("get_source", {"source": str(source)}),
        ("get_source", {"source": str(uuid4())}),
        ("get_metrics", {}),
    ]
    async with serving(db_url, operator_metrics_cache_seconds=300) as server:

        async def told() -> list[tuple[int, bytes]]:
            answers = [await server.raw_call(name, given, mode=mode) for name, given in calls]
            assert all(no_store(each) for each in answers)
            return [(each.status_code, each.content) for each in answers]

        async def constants() -> list[tuple[int, bytes]]:
            asked = [await server.raw(each, params_of(each), mode=mode) for each in ASKED[:2]]
            return [(each.status_code, each.content) for each in asked]

        refused = [(403, FORBIDDEN_BODY)] * len(calls)
        always = await constants()
        assert always[1][0] == 200
        assert await told() == refused  # unknown
        await operator(aconn, MCP_NAME)
        assert [status for status, _ in await told()] == [200] * len(calls)
        await operator(aconn, MCP_NAME, enabled=False)
        assert await told() == refused
        assert await constants() == always
        assert CANARY not in str(always)
