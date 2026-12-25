"""The four hours of one request (M13-22 decision 1), without a service: the test moves the time.

Mutations: the limit cancels once, and its task goes on after the request."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from brain.config import Settings
from brain.core.operator_request_process import Own
from brain.core.operator_request_steps_policy import DONE, STOPPED, UNKNOWN
from brain.operations import runner_steps

pytestmark = pytest.mark.anyio

BOUND = 60.0


class Time:
    """Each pause lasts until the test lets the time go on."""

    def __init__(self) -> None:
        self.pauses: list[float] = []
        self.goes_on = asyncio.Event()

    async def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        await self.goes_on.wait()
        await asyncio.sleep(0)


async def carried(time: Time, ended: list[tuple[Any, ...]]) -> str | None:
    request: Any = SimpleNamespace(steps=[{"action": "ensure_bucket"}])

    def says(*given: Any) -> None:
        ended.append(given)

    carry_out = runner_steps.carrying_out(Own(Settings()), sleep=time.sleep)
    return await carry_out(request, says)  # type: ignore[arg-type]


async def test_work_that_loses_a_cancellation_is_cancelled_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    time, begun, lost = Time(), asyncio.Event(), 0

    async def stubborn(own: Own, request: object, step: Mapping[str, Any]) -> Any:
        nonlocal lost
        begun.set()
        while True:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                lost += 1
                if lost == 2:  # the first one is lost
                    raise

    monkeypatch.setattr(runner_steps, "ACTIONS", {"ensure_bucket": stubborn})
    before = asyncio.all_tasks()
    ended: list[tuple[Any, ...]] = []
    task = asyncio.create_task(carried(time, ended))
    await asyncio.wait_for(begun.wait(), BOUND)
    await asyncio.sleep(0)
    assert time.pauses == [4 * 3600.0]
    time.goes_on.set()
    await asyncio.wait({task}, timeout=BOUND)
    assert lost == 2
    assert await task == STOPPED
    assert (ended, lost) == ([(UNKNOWN, STOPPED)], 2)
    assert set(time.pauses[1:]) == {30.0}
    await nothing_more_than(before)


async def test_the_limit_goes_with_its_request(monkeypatch: pytest.MonkeyPatch) -> None:
    async def done(own: Own, request: object, step: Mapping[str, Any]) -> Any:
        await asyncio.sleep(0)  # the limit has begun
        return None, None

    monkeypatch.setattr(runner_steps, "ACTIONS", {"ensure_bucket": done})
    before, time = asyncio.all_tasks(), Time()
    ended: list[tuple[Any, ...]] = []
    assert await asyncio.create_task(carried(time, ended)) is None
    assert ended == [(DONE, None, None)]
    assert time.pauses == [4 * 3600.0]
    await nothing_more_than(before)


async def nothing_more_than(before: set[asyncio.Task[Any]]) -> None:
    """A task that was cancelled ends within a few turns; one that was not never does."""
    for _ in range(20):
        await asyncio.sleep(0)
    assert asyncio.all_tasks() - before == set()
