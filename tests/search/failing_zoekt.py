"""A Zoekt that stops answering in one part of a search (M08-23): its list, the candidates or the
lines. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Final, Literal

import httpx

Part = Literal["list", "candidates", "lines"]
PARTS: Final[tuple[Part, ...]] = ("list", "candidates", "lines")
MARK: Final = "LEAK-CANARY-zoekt"
Failure = Callable[[Part], Awaitable[httpx.Response]]


def part_of(request: httpx.Request) -> Part:
    if request.url.path == "/api/list":
        return "list"
    return "lines" if json.loads(request.content)["Opts"].get("ChunkMatches") else "candidates"


class Fails(httpx.AsyncBaseTransport):
    """``inner``, but from the ``nth`` request of ``part`` on that part gets ``failure``.
    ``asked`` holds the part of every request, answered or not."""

    def __init__(
        self, inner: httpx.AsyncBaseTransport, part: Part, failure: Failure, nth: int = 1
    ) -> None:
        self.inner, self.part, self.failure, self.nth = inner, part, failure, nth
        self.asked: list[Part] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        part = part_of(request)
        self.asked.append(part)
        if part == self.part and self.asked.count(part) >= self.nth:
            return await self.failure(part)
        return await self.inner.handle_async_request(request)


async def refused(part: Part) -> httpx.Response:
    raise httpx.ConnectError(MARK)


async def never(part: Part) -> httpx.Response:
    await asyncio.Event().wait()
    raise AssertionError


def answers(status: int, content: str) -> Failure:
    async def answer(part: Part) -> httpx.Response:
        return httpx.Response(status, text=content)

    return answer


def cut_short(counter: str) -> Failure:
    """An answer without anything, which says that it is not whole."""

    async def answer(part: Part) -> httpx.Response:
        whole = {"List": {"Repos": None}} if part == "list" else {"Result": {"Files": None}}
        return httpx.Response(200, json={name: {**it, counter: 1} for name, it in whole.items()})

    return answer


# Every way in which the code index is unavailable. ``never`` passes a deadline.
UNAVAILABLE: Final[dict[str, Failure]] = {
    "refused": refused,
    "503": answers(503, MARK),
    "never": never,
    **{counter: cut_short(counter) for counter in ("Crashes", "FilesSkipped", "ShardsSkipped")},
}
# And in which our request or its answer is wrong.
REJECTED: Final[dict[str, Failure]] = {
    "400": answers(400, MARK),
    "no JSON": answers(200, f'{{"Result": "{MARK}'),
    "wrong shape": answers(200, f'["{MARK}"]'),
}
