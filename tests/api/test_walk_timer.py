"""The product's ``Timer`` of ``brain.api.walk_turns``, with the real event loop
(``docs/work/M10-21.md`` criterion 2). Nothing here says how late it may ring: that would be a race
against the clock."""

from __future__ import annotations

import asyncio

import pytest

from brain.api.walk_turns import Timer, Turns

pytestmark = pytest.mark.anyio


def product_timer() -> Timer:
    return Turns()._timer()


async def test_the_timer_never_rings_before_its_time() -> None:
    timer = product_timer()
    loop = asyncio.get_running_loop()
    rang: list[tuple[float, float]] = []
    done = asyncio.Event()
    waits = [0.0201 + 0.0001 * n for n in range(10)] + [0.0, -0.01]
    began = timer.time()

    def ring(when: float) -> None:
        rang.append((when, loop.time()))
        if len(rang) == len(waits):
            done.set()

    for wait in waits:
        timer.call_at(began + wait, ring, began + wait)
    await asyncio.wait_for(done.wait(), 30)

    assert all(at >= when for when, at in rang)


async def test_a_cancelled_alarm_never_rings() -> None:
    timer = product_timer()
    rang: list[str] = []
    later = asyncio.Event()
    now = timer.time()
    before_it_starts = timer.call_at(now + 0.02, rang.append, "a")
    before_it_starts.cancel()
    while_it_sleeps = timer.call_at(now + 0.02, rang.append, "b")
    await asyncio.sleep(0)
    while_it_sleeps.cancel()
    timer.call_at(now + 0.03, later.set)

    await asyncio.wait_for(later.wait(), 30)

    assert rang == []


async def test_the_timer_asks_the_loop_for_a_wait_that_ends_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loop's sleep is replaced by one that moves a clock of the test."""
    timer = product_timer()
    # The loop itself as the timer would ring up to a millisecond late, and waits for no early time.
    assert timer is not asyncio.get_running_loop()
    now = [100.0]
    asked: list[float] = []
    rang: list[float] = []
    done = asyncio.Event()
    real_sleep = asyncio.sleep

    async def sleep(delay: float) -> None:
        asked.append(delay)
        now[0] += delay if delay > 0 else 0.0005
        await real_sleep(0)

    def ring() -> None:
        rang.append(now[0])
        done.set()

    monkeypatch.setattr(timer, "time", lambda: now[0], raising=False)
    monkeypatch.setattr(asyncio, "sleep", sleep)  # the one that walk_turns calls
    timer.call_at(100.25, ring)
    await asyncio.wait_for(done.wait(), 30)

    assert asked[0] == pytest.approx(0.248)
    assert asked[1:]  # then it only lets the loop turn
    assert set(asked[1:]) == {0}
    assert rang[0] >= 100.25
