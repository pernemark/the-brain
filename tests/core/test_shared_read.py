"""``brain.core.shared_read``: one read for everybody who waited before it began
(``docs/work/M12-103.md`` decision 1, criteria 1, 3 and 4). The order is made by gates and by the
turns of the event loop, never by time. What the operator's token makes of it is in
``test_operator_token.py``. Synthetic data only."""

from __future__ import annotations

import asyncio
import gc
import threading
import weakref
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core.shared_read import ReadFailed, SharedRead
from brain.core.single_thread import SingleThread

pytestmark = pytest.mark.anyio

NAME = "synthetic-shared-read"
CANARY = "canary-in-what-was-read"


class Reads:
    """A read whose result is its own number. Each waits in its thread for its own gate."""

    def __init__(self) -> None:
        self.gates: list[threading.Event] = []
        self.shared = SharedRead(SingleThread(NAME), self._read)

    def _read(self) -> int:
        gate = threading.Event()
        self.gates.append(gate)
        number = len(self.gates)
        assert gate.wait(30)
        return number

    async def begun(self, number: int) -> None:
        """The read of this number is in its thread."""
        async with asyncio.timeout(20):
            while len(self.gates) < number:
                await asyncio.sleep(0.001)

    async def under_way(self) -> asyncio.Task[int]:
        """One asks, and his read is in its thread."""
        first = asyncio.create_task(self.shared.read())
        await self.begun(1)
        return first

    async def let_go(self, number: int) -> None:
        await self.begun(number)
        self.gates[number - 1].set()


async def asking(shared: SharedRead[Any], count: int) -> list[asyncio.Task[Any]]:
    """So many have asked, and wait, when this returns."""
    asked = [asyncio.create_task(shared.read()) for _ in range(count)]
    await asyncio.sleep(0)
    return asked


@pytest.fixture
async def reported() -> AsyncIterator[list[dict[str, Any]]]:
    """What asyncio reports: a lost task, or an error that nobody took."""
    found: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    before = loop.get_exception_handler()
    loop.set_exception_handler(lambda _, context: found.append(context))
    yield found
    loop.set_exception_handler(before)


async def test_all_who_waited_share_one_read_and_who_asks_later_does_not() -> None:
    reads = Reads()
    first = await reads.under_way()
    second = await asking(reads.shared, 200)
    assert len(reads.gates) == 1
    await reads.let_go(1)
    await reads.begun(2)
    third = await asking(reads.shared, 200)  # the second read has begun, and has no result yet
    await reads.let_go(2)
    await reads.let_go(3)
    assert await first == 1
    assert await asyncio.gather(*second) == [2] * 200
    assert await asyncio.gather(*third) == [3] * 200
    assert len(reads.gates) == 3


async def test_a_result_is_not_kept_for_who_asks_next() -> None:
    reads = Reads()
    for number in (1, 2, 3):
        (asked,) = await asking(reads.shared, 1)
        await reads.let_go(number)
        assert await asked == number


async def test_who_leaves_takes_nothing_from_the_others(reported: list[dict[str, Any]]) -> None:
    reads = Reads()
    first = await reads.under_way()
    group = await asking(reads.shared, 40)
    leaving = [first, *group[:20]]  # the first of each group among them
    for each in leaving:
        each.cancel()
    await asyncio.wait(leaving)
    assert all(each.cancelled() for each in leaving)
    await reads.let_go(1)
    await reads.let_go(2)
    assert await asyncio.gather(*group[20:]) == [2] * 20
    gc.collect()
    assert reported == []


async def test_a_read_that_nobody_waits_for_is_done_once(reported: list[dict[str, Any]]) -> None:
    reads = Reads()
    asked = [await reads.under_way(), *await asking(reads.shared, 20)]
    for each in asked:
        each.cancel()
    await asyncio.wait(asked)
    joined = asyncio.create_task(reads.shared.read())  # the group that they left is still open
    await reads.let_go(1)
    await reads.let_go(2)
    assert await joined == 2
    await ended(reads.shared)
    gc.collect()
    assert (len(reads.gates), reported) == (2, [])


async def ended(shared: SharedRead[Any]) -> None:
    """The tasks of the reads have ended."""
    async with asyncio.timeout(20):
        while shared._tasks:
            await asyncio.sleep(0)


# --- errors ---------------------------------------------------------------------------------------


def told(error: BaseException) -> tuple[str, str, bool]:
    assert type(error) is ReadFailed
    linked = error.__cause__ is not None or error.__context__ is not None
    return str(error), error.error, linked


async def test_an_error_of_the_read_is_told_to_all_without_its_text(
    reported: list[dict[str, Any]],
) -> None:
    fails = True

    def work() -> str:
        if fails:
            held = CANARY  # in the frame of the error too
            raise ValueError(held)
        return "read"

    shared = SharedRead(SingleThread(NAME), work)
    found = await asyncio.gather(*await asking(shared, 20), return_exceptions=True)
    assert {told(each) for each in found} == {("the read failed", "ValueError", False)}
    assert len({id(each) for each in found}) == 20  # one each, so no traceback grows with the rest
    frames = [frame for each in found for frame in frames_of(each)]
    assert CANARY not in repr([frame.f_locals for frame in frames])
    fails = False
    assert await shared.read() == "read"
    gc.collect()
    assert reported == []


def frames_of(error: BaseException) -> list[Any]:
    found, at = [], error.__traceback__
    while at is not None:
        if at.tb_frame.f_code.co_filename.endswith("shared_read.py"):
            found.append(at.tb_frame)
        at = at.tb_next
    assert found
    return found


async def test_a_thread_that_does_not_start_is_told_to_all_and_the_next_read_works(
    monkeypatch: pytest.MonkeyPatch, reported: list[dict[str, Any]]
) -> None:
    reads = Reads()

    def refused(self: threading.Thread) -> None:
        raise RuntimeError("canary: no thread")

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", refused)
        found = await asyncio.gather(*await asking(reads.shared, 20), return_exceptions=True)
    assert {told(each) for each in found} == {("the read failed", "RuntimeError", False)}
    assert reads.gates == []
    (asked,) = await asking(reads.shared, 1)
    await reads.let_go(1)
    assert await asked == 1
    gc.collect()
    assert reported == []


@pytest.mark.parametrize("turns", [0, 1], ids=["before its first step", "while it waits"])
async def test_at_the_end_of_the_process_nobody_is_left_waiting(
    turns: int, reported: list[dict[str, Any]]
) -> None:
    """The end cancels every task, that of the read too, at whatever point it is."""
    reads = Reads()
    first = await reads.under_way()
    before = asyncio.all_tasks()
    group = await asking(reads.shared, 20)
    for _ in range(turns):
        await asyncio.sleep(0)
    (own,) = asyncio.all_tasks() - before - set(group)
    own.cancel()
    found = await asyncio.gather(*group, return_exceptions=True)
    assert {told(each) for each in found} == {("the read failed", "CancelledError", False)}
    (asked,) = await asking(reads.shared, 1)  # a new one
    await reads.let_go(1)
    await reads.let_go(2)
    assert (await first, await asked) == (1, 2)
    gc.collect()
    assert reported == []


# --- nothing is kept ------------------------------------------------------------------------------


async def test_the_object_keeps_neither_a_result_nor_a_task() -> None:
    class Result:
        pass

    shared = SharedRead(SingleThread(NAME), Result)
    found = weakref.ref(await shared.read())
    async with asyncio.timeout(20):
        while found() is not None:  # until the thread has ended too, which had it last
            await asyncio.sleep(0.001)
            gc.collect()
    assert (shared._open, shared._tasks) == (None, set())
    assert repr(shared) == f"<SharedRead <SingleThread {NAME}>>"
