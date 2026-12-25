"""One request to an ASGI app inside this process (``docs/work/M10-7.md`` decision 1,
``docs/work/M13-27.md``): :func:`get`, and :func:`request` with a method and a body.

Not an HTTP client: those log the address of a request, the text of a search included. The app's
own limits, checks and refusals apply to the request as to any other, by the client address it is
given. Which headers are sent on is the caller's decision. Nothing is caught or logged here.

:data:`OPERATOR_DOOR` is the key of the scope that tells the operator app through which door a
request came (``docs/work/M13-15.md`` decision 3). Only :func:`request` writes it. A server builds
a scope from what it got over the network and has no such key, so nobody outside can set it or take
it away. Only ``brain.operations`` names it besides this module (architecture rule
``operator-door``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote

from starlette.types import ASGIApp, Message, Scope

RawHeaders = list[tuple[bytes, bytes]]
OPERATOR_DOOR: Final = "brain.core.asgi_call.operator_door"


@dataclass(frozen=True, repr=False)
class Answer:
    status: int
    headers: RawHeaders
    body: bytes

    def __repr__(self) -> str:
        return f"<Answer {self.status}>"


def values(headers: RawHeaders, name: bytes) -> list[str]:
    """Every value of the header ``name`` (lower case), as it came."""
    return [value.decode("latin-1") for key, value in headers if key.lower() == name]


async def get(
    app: ASGIApp, path: str, query: Iterable[tuple[str, str]], headers: RawHeaders, client: Any
) -> Answer:
    """The whole answer of ``app`` to a ``GET`` without a body, as :func:`request`."""
    return await request(app, "GET", path, query, headers, client)


async def request(
    app: ASGIApp,
    method: str,
    path: str,
    query: Iterable[tuple[str, str]],
    headers: RawHeaders,
    client: Any,
    *,
    body: bytes = b"",
    door: str | None = None,
) -> Answer:
    """The whole answer of ``app``. ``path`` holds nothing that would need decoding. ``door`` is
    the value of :data:`OPERATOR_DOOR`; without it the scope has no such key."""
    encoded = "&".join(f"{quote(name, safe='')}={quote(value, safe='')}" for name, value in query)
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": encoded.encode("ascii"),
        "root_path": "",
        "headers": headers,
        "client": client,
        "server": None,
        "state": {},
    }
    if door is not None:
        scope[OPERATOR_DOOR] = door
    ended = asyncio.Event()
    asked = False
    status = 0
    head: RawHeaders = []
    answered = bytearray()

    async def receive() -> Message:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": body, "more_body": False}
        await ended.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        nonlocal status, head
        if message["type"] == "http.response.start":
            status, head = message["status"], list(message.get("headers", ()))
        elif message["type"] == "http.response.body":
            answered.extend(message.get("body", b""))
            if not message.get("more_body", False):
                ended.set()

    await app(scope, receive, send)
    if not ended.is_set():
        raise RuntimeError("the app gave no whole answer")
    return Answer(status, head, bytes(answered))
