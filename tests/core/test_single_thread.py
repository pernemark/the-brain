"""``brain.core.single_thread``: one daemon thread at a time (``docs/work/M13-7.md`` decision 7).
The operator token and the credential directory have the tests of their own use of it."""

from __future__ import annotations

import asyncio
import threading

import pytest

from brain.core.single_thread import SingleThread

pytestmark = pytest.mark.anyio
# A name for each test. A result is handed over just before its thread ends, so a thread of an
# earlier call can still be alive: no test waits for, or counts, threads by name alone.
RESULT = "synthetic-single-thread-result"
QUEUE = "synthetic-single-thread-queue"
REFUSED = "synthetic-single-thread-refused"


async def test_a_result_and_an_error_come_back_from_a_daemon_thread() -> None:
    worker = SingleThread(RESULT)
    thread = await worker.run(threading.current_thread)
    assert (thread.name, thread.daemon) == (RESULT, True)
    assert await worker.run(threading.current_thread) is not thread

    def fails() -> None:
        raise ValueError("synthetic")

    with pytest.raises(ValueError, match="synthetic") as info:
        await worker.run(fails)
    assert all(entry.name != "fails" for entry in info.traceback)  # its frames are not kept
    assert repr(worker) == f"<SingleThread {RESULT}>"


async def test_the_next_waits_for_the_thread_also_when_its_caller_gave_up() -> None:
    worker = SingleThread(QUEUE)
    gate = threading.Event()
    begun: list[int] = []
    ran: list[threading.Thread] = []  # the thread of the first call's work
    before = set(threading.enumerate())

    def started() -> list[threading.Thread]:
        return [each for each in threading.enumerate() if each.name == QUEUE and each not in before]

    def hangs() -> None:
        ran.append(threading.current_thread())
        gate.wait(30)

    first = asyncio.create_task(worker.run(hangs, lambda: begun.append(1)))
    second = asyncio.create_task(worker.run(lambda: "second", lambda: begun.append(2)))
    try:
        async with asyncio.timeout(10):
            while not (begun and ran):
                await asyncio.sleep(0.005)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):  # one that gives up in the queue leaves nothing
                await worker.run(lambda: begun.append(3))
        assert begun == [1]
        assert started() == ran  # one thread at a time, and it is the first call's
        assert len(ran) == 1
        assert not second.done()
    finally:
        gate.set()
    assert await second == "second"
    assert begun == [1, 2]


async def test_a_thread_that_does_not_start_gives_the_slot_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = SingleThread(REFUSED)

    def refused(_: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", refused)
        with pytest.raises(RuntimeError):
            await worker.run(lambda: 1)
    assert await worker.run(lambda: 1) == 1
