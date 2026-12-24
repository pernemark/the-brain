"""One ``GET`` to the read API inside this process, over ASGI (``docs/work/M10-7.md`` decision 1).

Not an HTTP client: those log the address of a request, the text of a search included. The read
API's own limits, checks and refusals apply to the request as to any other, by the client address
it is given. Nothing is caught here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote

from starlette.types import ASGIApp, Message, Scope

RawHeaders = list[tuple[bytes, bytes]]

SOURCES: Final = b"x-brain-sources"
FORWARDED: Final = frozenset({b"authorization", SOURCES, b"x-forwarded-for", b"x-request-id"})
"""The only headers of a request that reach the read API, as they came, repeats included."""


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


def forwarded(headers: RawHeaders, sources: str | None) -> RawHeaders:
    """What to send for a request with ``headers``; ``sources`` replaces its own scope header."""
    kept = [pair for pair in headers if pair[0].lower() in FORWARDED]
    if sources is None:
        return kept
    others = [pair for pair in kept if pair[0].lower() != SOURCES]
    return [*others, (SOURCES, sources.encode("ascii"))]


async def get(
    app: ASGIApp, path: str, query: Iterable[tuple[str, str]], headers: RawHeaders, client: Any
) -> Answer:
    """The whole answer of ``app``. ``path`` holds nothing that would need decoding."""
    encoded = "&".join(f"{quote(name, safe='')}={quote(value, safe='')}" for name, value in query)
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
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
    ended = asyncio.Event()
    asked = False
    status = 0
    head: RawHeaders = []
    body = bytearray()

    async def receive() -> Message:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await ended.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        nonlocal status, head
        if message["type"] == "http.response.start":
            status, head = message["status"], list(message.get("headers", ()))
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))
            if not message.get("more_body", False):
                ended.set()

    await app(scope, receive, send)
    if not ended.is_set():
        raise RuntimeError("the read API gave no whole answer")
    return Answer(status, head, bytes(body))
