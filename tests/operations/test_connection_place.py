"""The one place for a connection test in the console (``docs/work/M13-29.md`` decision 4 and
criterion 7): who gives way to whom, and that nothing begins before the last one has ended. No
service; the time is the test's."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from brain.core.connector_api import ConnectorError
from brain.operations.test_place import (
    AGAIN_SECONDS,
    WAIT_SECONDS,
    Busy,
    GaveWay,
    Place,
    PlaceTaken,
)
from tests.core.operator_request_loop_support import BOUND, Time, until

pytestmark = pytest.mark.anyio


class Work:
    """Works until it may end. ``stubborn``: so many cancellations it takes no notice of."""

    def __init__(self, log: list[str], name: str, *, stubborn: int = 0, gives: Any = None) -> None:
        self.log, self.name, self.stubborn, self.gives = log, name, stubborn, gives
        self.go = asyncio.Event()
        self.cancelled = 0

    async def __call__(self) -> Any:
        self.log.append(f"{self.name} begins")
        try:
            while True:
                try:
                    await self.go.wait()
                except asyncio.CancelledError:
                    self.cancelled += 1
                    if self.cancelled > self.stubborn:
                        raise
                    continue
                if isinstance(self.gives, Exception):
                    raise self.gives
                return self.gives
        finally:
            self.log.append(f"{self.name} ends")


class Case:
    def __init__(self) -> None:
        self.time = Time()
        self.place = Place(self.time.sleep)
        self.log: list[str] = []

    def work(self, name: str, **options: Any) -> Work:
        return Work(self.log, name, **options)

    def person(self, work: Work, seconds: float = BOUND) -> asyncio.Task[Any]:
        until = asyncio.get_running_loop().time() + seconds
        return asyncio.create_task(self.place.for_person(work, until))

    def request(self, work: Work) -> asyncio.Task[Any]:
        return asyncio.create_task(self.place.for_request(work))

    async def logged(self, *lines: str) -> None:
        await until(lambda: self.log == [*lines])


@pytest.fixture
async def case() -> Case:
    return Case()


async def settled() -> None:
    """Whatever can go on has gone on: no time passes in these tests by itself."""
    for _ in range(50):
        await asyncio.sleep(0)


Ask = Callable[[Case, Work], Awaitable[Any]]


@pytest.mark.parametrize("ask", [Case.person, Case.request])
async def test_what_the_work_gives_comes_back(case: Case, ask: Ask) -> None:
    good, bad = case.work("one", gives=7), case.work("two", gives=RuntimeError("canary"))
    good.go.set()
    bad.go.set()
    assert await ask(case, good) == 7
    with pytest.raises(RuntimeError, match="canary"):
        await ask(case, bad)
    assert await ask(case, good) == 7  # the place is free after an error


async def test_a_second_person_is_refused_at_once(case: Case) -> None:
    first, second = case.work("one"), case.work("two")
    one = case.person(first)
    await case.logged("one begins")
    with pytest.raises(PlaceTaken):
        await case.person(second)
    assert first.cancelled == 0
    first.go.set()
    await one
    second.go.set()
    await case.person(second)


async def test_a_persons_test_that_takes_too_long_keeps_the_place(case: Case) -> None:
    work, next_one = case.work("one", stubborn=1), case.work("two")
    with pytest.raises(TimeoutError):
        await case.person(work, 0.0)
    await until(lambda: work.cancelled == 1)
    with pytest.raises(PlaceTaken):
        await case.person(next_one)
    waiting = case.request(next_one)
    await settled()
    assert case.log == ["one begins"]
    work.go.set()
    await case.logged("one begins", "one ends", "two begins")
    next_one.go.set()
    await waiting


async def test_a_request_gives_way_and_is_over_before_the_person_begins(case: Case) -> None:
    asked, wanted = case.work("request", stubborn=1), case.work("person", gives="report")
    request = case.request(asked)
    await case.logged("request begins")
    person = case.person(wanted)
    await until(lambda: asked.cancelled == 1)
    with pytest.raises(PlaceTaken):  # another person, while the first one waits
        await case.person(case.work("other"))
    await settled()
    assert case.log == ["request begins"]  # it takes no notice, so the person waits
    case.time.go_on(AGAIN_SECONDS - 1)
    await settled()
    assert asked.cancelled == 1
    case.time.go_on(1)
    with pytest.raises(GaveWay):
        await request
    await case.logged("request begins", "request ends", "person begins")
    wanted.go.set()
    assert await person == "report"
    assert wanted.cancelled == 0


PASSED, FAILED_REPORT = {"passed": True}, {"passed": False}


@pytest.mark.parametrize(
    "gives",
    [PASSED, FAILED_REPORT, ConnectorError("canary"), RuntimeError("canary")],
    ids=["a report that passed", "one that did not", "a connector's error", "another error"],
)
async def test_what_cancelled_work_makes_of_that_does_not_count(case: Case, gives: Any) -> None:
    """The place cannot tell a true report from what a connector says when it is cancelled
    (M13-38 decision 8). Mutation: what the work gives, taken as the result."""
    asked = case.work("request", stubborn=1, gives=gives)
    request = case.request(asked)
    await case.logged("request begins")
    wanted = case.work("person", gives="report")
    person = case.person(wanted)
    await until(lambda: asked.cancelled == 1)
    asked.go.set()
    with pytest.raises(GaveWay):
        await request
    wanted.go.set()
    assert await person == "report"


async def test_a_person_who_waited_too_long_leaves_no_trace(case: Case) -> None:
    asked = case.work("request", stubborn=1)
    request = case.request(asked)
    await case.logged("request begins")
    with pytest.raises(TimeoutError):
        await case.person(case.work("person"), 0.0)
    assert case.log == ["request begins"]
    asked.go.set()  # cancelled or not, it ends
    await asyncio.wait({request})
    after = case.work("after")
    after.go.set()
    await case.request(after)
    assert after.cancelled == 0  # nobody wants the place any more


async def test_a_request_waits_for_a_person_and_not_for_ever(case: Case) -> None:
    held, waits = case.work("person"), case.work("request")
    person = case.person(held)
    await case.logged("person begins")
    request = case.request(waits)
    await case.time.asleep(WAIT_SECONDS)
    held.go.set()
    await person
    await case.logged("person begins", "person ends", "request begins")
    assert not case.time.sleeping(WAIT_SECONDS)
    waits.go.set()
    await request

    again, late = case.work("again"), case.work("late")
    person = case.person(again)
    await until(lambda: case.log[-1] == "again begins")
    request = case.request(late)
    await case.time.asleep(WAIT_SECONDS)
    case.time.go_on(WAIT_SECONDS)
    with pytest.raises(Busy):
        async with asyncio.timeout(BOUND):  # without the look at the time it waits for ever
            await request
    assert (again.cancelled, "late begins" in case.log) == (0, False)
    again.go.set()
    await person


async def test_a_cancelled_request_comes_back_when_its_work_has_ended(case: Case) -> None:
    asked = case.work("request", stubborn=1)
    request = case.request(asked)
    await case.logged("request begins")
    request.cancel()
    await until(lambda: asked.cancelled == 1)
    await settled()
    assert not request.done()
    case.time.go_on(AGAIN_SECONDS)
    with pytest.raises(asyncio.CancelledError):
        await request
    assert case.log == ["request begins", "request ends"]
    after = case.work("after")
    after.go.set()
    await case.person(after)


async def test_a_request_that_waits_and_is_cancelled_takes_nothing(case: Case) -> None:
    held = case.work("person")
    person = case.person(held)
    await case.logged("person begins")
    request = case.request(case.work("request"))
    await case.time.asleep(WAIT_SECONDS)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    held.go.set()
    await person
    assert case.log == ["person begins", "person ends"]
