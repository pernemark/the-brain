"""Giving the event loop its turns (M07-3 decision 10, M07-9).

An adapter's ``extract`` is a coroutine and the guard's time-out fires only at an ``await``, so
each adapter awaits :func:`breathe` between slices of at most ``SLICE_BYTES`` characters: the job's
lease heartbeat keeps running and a time-out stops the work at the next slice.

What follows an adapter has no slices: encoding and decoding a result at the model's bounds take
seconds, so they run in a thread through :func:`off_loop`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from brain.extraction import line_blocks_calc
from brain.extraction.document import Document
from brain.extraction.line_blocks_calc import Builder, line_slices


async def breathe() -> None:
    await asyncio.sleep(0)


async def within[Made](seconds: float, call: Awaitable[Made]) -> Made | None:
    """What ``call`` gives, or ``None`` if it takes longer than ``seconds``: a deadline for one
    exchange of an adapter, inside the guard's own (M07-6)."""
    try:
        async with asyncio.timeout(seconds):
            return await call
    except TimeoutError:
        return None


async def off_loop[Given, Made](function: Callable[[Given], Made], value: Given) -> Made:
    """``function(value)`` in a thread, for a pure function whose cost the model's bounds limit.
    A cancellation propagates at once; the thread cannot be stopped, ends by itself and its
    result is dropped."""
    return await asyncio.to_thread(function, value)


type OffLoop = Callable[[Callable[[Any], Any], Any], Awaitable[Any]]
""":func:`off_loop`, or a bounded form of it that a caller brings."""


class LineScanner(Protocol):
    @property
    def builder(self) -> Builder: ...

    def feed(self, number: int, line: str) -> None: ...

    def close(self) -> None: ...


async def scan_lines(text: str, scanner: LineScanner) -> Document:
    """Feed the lines of ``text`` to ``scanner``, a slice at a time, and give its document."""
    builder = scanner.builder
    number = 0
    for lines in line_slices(text):
        for line in lines:
            number += 1
            if number > line_blocks_calc.LINE_LIMIT:
                scanner.close()
                builder.stop(number)
            if builder.stopped is not None:
                return builder.document()
            scanner.feed(number, line)
        await breathe()
    scanner.close()
    return builder.document()
