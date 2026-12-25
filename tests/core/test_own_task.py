"""Work in a task of its own, and the count of lost statements (``docs/work/M13-20.md``, the
amendment of 2026-12-25 on clients that leave). No service."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import anyio
import pytest

from brain.core import own_task
from brain.core.own_task import LostStatements, OwnTasks

pytestmark = pytest.mark.anyio


class Work:
    """Ends ``cleanup`` seconds after its cancellation, or at :attr:`go`. Notes what it meets."""

    def __init__(self, cleanup: float = 0.0, *, deaf: int = 0) -> None:
        self.began = asyncio.Event()
        self.go = asyncio.Event()
        self.cancelled = 0
        self.ended = False
        self._cleanup = cleanup
        self._deaf = deaf

    async def __call__(self) -> str:
        self.began.set()
        try:
            await self.go.wait()
            return "done"
        except asyncio.CancelledError:
            self.cancelled = 1
            await self._tidy()
            raise
        finally:
            self.ended = True

    async def _tidy(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._cleanup)
                return
            except asyncio.CancelledError:
                self.cancelled += 1
                if self.cancelled > self._deaf:
                    raise


async def test_the_result_and_the_error_come_out() -> None:
    tasks = OwnTasks()
    work = Work()
    work.go.set()
    assert await tasks.run(work) == "done"

    async def breaks() -> None:
        raise LookupError("synthetic")

    with pytest.raises(LookupError):
        await tasks.run(breaks)


async def test_a_scope_cancels_the_work_once_and_waits_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scope of a client that has left cancels at every turn of the loop: the work meets one
    cancellation, and the waiting is not repeated."""
    waits = 0
    real = asyncio.wait

    async def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal waits
        waits += 1
        return await real(*args, **kwargs)

    monkeypatch.setattr(asyncio, "wait", counted)
    work = Work(cleanup=0.5)
    with anyio.move_on_after(0.05) as scope:
        await OwnTasks().run(work)
    assert scope.cancelled_caught
    assert (work.ended, work.cancelled) == (True, 1)
    assert waits < 10


async def test_no_further_cancellation_ends_the_wait() -> None:
    work = Work(cleanup=0.4)
    caller = asyncio.create_task(OwnTasks().run(work))
    await work.began.wait()
    for _ in range(4):
        caller.cancel()
        await asyncio.sleep(0.05)
        assert not caller.done()
    await asyncio.gather(caller, return_exceptions=True)
    assert caller.cancelled()
    assert (work.ended, work.cancelled) == (True, 1)


async def test_work_that_does_not_end_is_cancelled_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(own_task, "LEFT", 0.3)
    monkeypatch.setattr(own_task, "STEP", 0.1)
    work = Work(cleanup=60, deaf=3)
    caller = asyncio.create_task(OwnTasks().run(work))
    await work.began.wait()
    caller.cancel()
    await asyncio.sleep(0.15)
    assert work.cancelled == 1
    async with asyncio.timeout(5):
        await asyncio.gather(caller, return_exceptions=True)
    assert (work.ended, work.cancelled) == (True, 4)


async def test_the_error_of_work_whose_caller_left_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def breaks() -> None:
        try:
            await asyncio.sleep(60)
        finally:
            raise LookupError("canary")

    with caplog.at_level(logging.DEBUG), anyio.move_on_after(0.01):
        await OwnTasks().run(breaks)
    assert "canary" not in caplog.text


async def test_the_end_waits_for_what_was_cancelled_and_for_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tasks = OwnTasks()
    left, kept = Work(cleanup=0.3), Work()
    leaving, staying = (asyncio.create_task(tasks.run(each)) for each in (left, kept))
    await left.began.wait()
    await kept.began.wait()
    leaving.cancel()
    await asyncio.sleep(0)
    await tasks.ended()
    assert (left.ended, kept.ended, kept.cancelled) == (True, False, 0)
    kept.go.set()
    assert await staying == "done"
    await asyncio.gather(leaving, return_exceptions=True)

    monkeypatch.setattr(own_task, "END_SECONDS", 0.1)
    slow = Work(cleanup=1)
    leaving = asyncio.create_task(tasks.run(slow))
    await slow.began.wait()
    leaving.cancel()
    await asyncio.sleep(0)
    started = time.monotonic()
    await tasks.ended()
    assert not slow.ended
    assert time.monotonic() - started < 0.8
    await asyncio.gather(leaving, return_exceptions=True)


class Clock:
    now = 50.0

    def __call__(self) -> float:
        return self.now


def test_a_lost_statement_counts_for_its_bound_from_the_loss_on() -> None:
    clock = Clock()
    lost = LostStatements(clock)
    assert lost.count() == 0
    clock.now += 30
    lost.add(10)
    lost.add(120)
    assert (lost.count(), lost.count(over=10), lost.count(over=120)) == (2, 1, 0)
    clock.now += 10.9
    assert lost.count() == 2
    clock.now += 0.1
    assert (lost.count(), lost.count(over=10)) == (1, 1)
    clock.now += 109.9
    assert lost.count() == 1
    clock.now += 0.1
    assert lost.count() == 0


def test_what_is_over_is_not_kept() -> None:
    clock = Clock()
    lost = LostStatements(clock)
    for _ in range(100):
        lost.add(1)
        clock.now += 1
    assert len(lost._until) <= 3
