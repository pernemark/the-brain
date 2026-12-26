"""Harness of the operator MCP server (M13-15): the console's app with a second authenticator, and
tool calls by hand-made JSON-RPC in both protocol modes, over ASGI. Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from starlette.types import Message, Receive, Scope, Send

from brain.core.asgi_call import OPERATOR_DOOR
from brain.core.identity import CallerAuthenticator
from brain.operations.operator_access import MCP_NAME
from brain.operations.request_performer import RequestPerformer
from brain.testing.fake_identity import FakeAuthenticator
from tests.mcp.support import MODERN, Headers, Told, message, protocol_headers, told
from tests.operations.console_support import Console, build_console
from tests.operations.support import HOUR, OPERATOR, AConn, operator

IDENTITIES = [OPERATOR, MCP_NAME]
UNAVAILABLE = Told("unavailable", True)
CLIENT = ("198.51.100.7", 40000)


@dataclass(frozen=True)
class Asked:
    """One request that a tool made to the app."""

    method: str
    path: str
    headers: list[tuple[bytes, bytes]]
    client: Any
    door: object


@dataclass(frozen=True)
class Answered:
    """What the app answered a request that a tool made. A test that looks for a text in what the
    app holds finds this list too, so the body is not shown."""

    method: str
    path: str
    status: int
    body: bytes = field(repr=False)


@dataclass
class Server:
    console: Console
    mcp_fake: FakeAuthenticator
    asked: list[Asked] = field(default_factory=list)
    answered: list[Answered] = field(default_factory=list)

    @property
    def app(self) -> Any:
        return self.console.app

    @property
    def connections(self) -> Any:
        return self.console.connections

    def token(self, name: str = MCP_NAME, kind: Any = "service") -> str:
        """A token of the authenticator of this door."""
        return self.mcp_fake.issue(kind, name, HOUR)

    def bearer(self) -> Headers:
        return [("Authorization", f"Bearer {self.token()}")]

    async def post(self, body: Any, headers: Headers) -> httpx.Response:
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        transport = httpx.ASGITransport(self.app, client=CLIENT)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            return await http.post("/mcp", content=content, headers=headers)

    async def raw(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        headers: Headers | None = None,
        *,
        mode: str = MODERN,
    ) -> httpx.Response:
        own = self.bearer() if headers is None else headers
        name = (params or {}).get("name")
        sent = [*protocol_headers(method, name, mode), *own]
        return await self.post(message(method, params, mode), sent)

    async def raw_call(
        self,
        name: str,
        arguments: Any = None,
        headers: Headers | None = None,
        *,
        mode: str = MODERN,
    ) -> httpx.Response:
        params = {"name": name, "arguments": {} if arguments is None else arguments}
        return await self.raw("tools/call", params, headers, mode=mode)

    async def call(self, *args: Any, **kwargs: Any) -> Told:
        return told(await self.raw_call(*args, **kwargs))


class _Recorder:
    """Outermost in the app: notes the requests that were made inside the process, and their
    answers."""

    def __init__(self, app: Any, asked: list[Asked], answered: list[Answered]) -> None:
        self.app = app
        self.asked = asked
        self.answered = answered

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or OPERATOR_DOOR not in scope:
            await self.app(scope, receive, send)
            return
        told = (scope["method"], scope["path"], list(scope["headers"]), scope["client"])
        self.asked.append(Asked(*told, scope[OPERATOR_DOOR]))
        status, parts = 0, []

        async def noting(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            else:
                parts.append(message.get("body", b""))
            await send(message)

        await self.app(scope, receive, noting)
        self.answered.append(Answered(*told[:2], status, b"".join(parts)))


@asynccontextmanager
async def serving(
    url: str,
    *,
    mcp_authenticator: CallerAuthenticator | None = None,
    performs: bool = False,
    **changes: Any,
) -> AsyncIterator[Server]:
    """The app, started. The part that carries requests out (M13-29) only when it ``performs``: it
    takes a connection by itself, which a test that counts them would see."""
    fake = FakeAuthenticator()
    changes.setdefault("operator_identities", IDENTITIES)
    console = build_console(url, mcp_authenticator=mcp_authenticator or fake, **changes)
    server = Server(console, fake)
    console.app.add_middleware(_Recorder, asked=server.asked, answered=server.answered)
    with pytest.MonkeyPatch.context() as patched:
        if not performs:
            patched.setattr(RequestPerformer, "start", lambda _: None)
        async with console.app.router.lifespan_context(console.app):
            yield server


async def identities(conn: AConn) -> None:
    """Both service identities, enabled."""
    for name in IDENTITIES:
        await operator(conn, name)
