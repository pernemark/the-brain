"""``brain.api.walk_turns`` with a clock that the test moves (``docs/work/M10-21.md`` criteria 2,
4 and 5). No service, no race against the real clock."""

from __future__ import annotations

import asyncio

import pytest

from brain.api.walk_turns import STEP, ClientLeft, TurnBusy, Turns
from tests.api.walk_clock import ManualClock, settle

pytestmark = pytest.mark.anyio
PART = STEP / 100
TICKS = 1200  # the clock is moved in parts of a step, so that a time between steps shows


async def stays() -> None:
    await asyncio.Event().wait()


class Line:
    """Requests of callers, each with its work, and when each answer left."""

    def __init__(self) -> None:
        self.clock = ManualClock()
        self.turns = Turns(timer=lambda: self.clock)
        self.sent: dict[str, float] = {}
        self.started: dict[str, float] = {}
        self.tasks: list[asyncio.Task[None]] = []

    async def request(
        self,
        name: str,
        work: float,
        *,
        caller: str = "one",
        longest: float = 100 * STEP,
        error: bool = False,
        left: asyncio.Event | None = None,
    ) -> asyncio.Task[None]:
        async def gone() -> None:
            assert left is not None
            await left.wait()

        async def run() -> None:
            try:
                async with self.turns.turn(caller, longest, gone if left else stays):
                    self.started[name] = self.clock.now
                    await self.clock.sleep(work)
                    if error:
                        raise LookupError
            finally:
                self.sent[name] = self.clock.now

        task = asyncio.ensure_future(run())
        self.tasks.append(task)
        await settle()
        return task

    async def run(self, until: float) -> None:
        for tick in range(round(until / PART) + 1):
            if tick * PART >= self.clock.now:
                await self.clock.move_to(tick * PART)

    def steps(self) -> dict[str, float]:
        return {name: round(when / STEP, 6) for name, when in self.sent.items()}


@pytest.mark.parametrize(
    ("parts", "step"), [(1, 1), (40, 1), (99, 1), (100, 1), (101, 2), (0, 1), (250, 3)]
)
async def test_an_answer_leaves_at_the_first_step_after_it_is_ready(parts: int, step: int) -> None:
    line = Line()
    await line.request("a", parts * PART)
    await line.run(4 * STEP)
    assert line.steps() == {"a": step}


@pytest.mark.parametrize("parts", [1, 99])
async def test_ten_at_once_leave_at_the_steps_one_to_ten(parts: int) -> None:
    line = Line()
    for n in range(10):
        await line.request(str(n), parts * PART)
    await line.run(12 * STEP)
    assert line.steps() == {str(n): n + 1 for n in range(10)}
    # One walk at a time: each begins at the step at which the one before it left.
    assert [round(line.started[str(n)] / STEP, 6) for n in range(10)] == list(range(10))


async def test_the_time_counts_from_when_the_turn_began() -> None:
    line = Line()
    await line.clock.move_to(0.3 * STEP)
    await line.request("a", 0.9 * STEP)  # ready at 1.2 steps, its turn began at 0.3
    await line.run(4 * STEP)
    assert line.steps() == {"a": 1.3}


async def test_an_error_waits_for_the_step_too() -> None:
    line = Line()
    task = await line.request("a", PART, error=True)
    await line.run(2 * STEP)
    assert line.steps() == {"a": 1}
    assert isinstance(task.exception(), LookupError)


async def test_another_caller_does_not_wait() -> None:
    line = Line()
    await line.request("a", PART)
    await line.request("b", PART)
    await line.request("c", PART, caller="two")
    await line.run(3 * STEP)
    assert line.steps() == {"a": 1, "c": 1, "b": 2}
    assert line.turns._lines == {}


async def test_a_turn_that_does_not_come_in_time_is_refused_at_a_step() -> None:
    line = Line()
    await line.request("a", 3.5 * STEP)
    late = await line.request("b", PART, longest=1.5 * STEP)
    await line.run(6 * STEP)
    assert line.steps() == {"b": 2, "a": 4}
    assert isinstance(late.exception(), TurnBusy)
    assert "b" not in line.started
    assert line.turns._lines == {}


async def test_a_client_that_leaves_in_the_queue_is_forgotten() -> None:
    before = asyncio.all_tasks()
    line = Line()
    gone = asyncio.Event()
    await line.request("a", PART)
    left = await line.request("b", PART, left=gone)
    await line.request("c", PART)
    gone.set()
    await settle()
    assert isinstance(left.exception(), ClientLeft)
    await line.run(4 * STEP)
    assert line.steps()["c"] == 2
    assert line.turns._lines == {}
    assert asyncio.all_tasks() - before == set()


async def test_a_client_that_leaves_at_its_step_ends_its_wait_and_not_its_turn() -> None:
    before = asyncio.all_tasks()
    line = Line()
    gone = asyncio.Event()
    await line.request("a", PART, left=gone)
    await line.request("b", PART)
    await line.run(0.5 * STEP)
    gone.set()
    await settle()
    assert line.steps() == {"a": 0.5}
    await line.run(0.99 * STEP)
    assert "b" not in line.started
    await line.run(3 * STEP)
    assert line.started["b"] == pytest.approx(STEP)
    assert line.steps()["b"] == 2
    assert line.turns._lines == {}
    assert line.clock.waiting == 0
    assert asyncio.all_tasks() - before == set()


async def test_a_cancelled_request_passes_the_turn_on_at_a_step() -> None:
    line = Line()
    first = await line.request("a", 9 * STEP)
    await line.request("b", PART)
    waiting = await line.request("c", PART)
    waiting.cancel()
    await line.run(0.4 * STEP)
    first.cancel()
    await line.run(3 * STEP)
    assert line.started["b"] == pytest.approx(STEP)
    assert line.steps()["b"] == 2
    assert line.turns._lines == {}


def test_the_step_and_its_repr() -> None:
    assert STEP == 0.25
    assert repr(Turns()) == "<Turns>"
