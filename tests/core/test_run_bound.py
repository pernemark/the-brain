"""``brain.core.run_bound`` without a database (M12-56 criteria 4 and 6). The waits are events
that are never set; only the bound and the step are time."""

from __future__ import annotations

import asyncio

import pytest

from brain.core import run_bound as module
from brain.core.run_bound import run_bound

pytestmark = pytest.mark.anyio

BOUND = 0.05
STEP = 0.1


@pytest.fixture(autouse=True)
def short_step(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "STEP", STEP)


async def hang(cleanups: int, ended: list[int]) -> None:
    """Wait for ever; then, after each cancellation, wait for ever again, ``cleanups`` times."""
    try:
        await asyncio.Event().wait()
    finally:
        ended.append(cleanups)
        if cleanups:
            await hang(cleanups - 1, ended)


@pytest.mark.parametrize("cleanups", [0, 1, 2])
async def test_up_to_three_waits_are_cut_and_end_as_a_time_out(cleanups: int) -> None:
    ended: list[int] = []

    async def run() -> None:
        async with run_bound(BOUND):
            await hang(cleanups, ended)

    running = asyncio.create_task(run())
    done, _ = await asyncio.wait({running}, timeout=5)
    if not done:  # a wait that was left over: cut it, so that the test ends
        running.cancel()
        await asyncio.wait({running}, timeout=5)
    assert done
    with pytest.raises(TimeoutError):
        running.result()
    assert len(ended) == cleanups + 1
    task = asyncio.current_task()
    assert task is not None
    assert task.cancelling() == 0


async def test_a_block_within_its_bound_is_not_cut_then_or_later() -> None:
    async with run_bound(BOUND):
        await asyncio.sleep(0)
    await asyncio.sleep(BOUND + 2 * STEP + 0.05)


async def test_no_bound() -> None:
    async with run_bound(None):
        await asyncio.sleep(BOUND + 2 * STEP + 0.05)


async def test_a_cancellation_from_outside_during_the_ending_stays_one() -> None:
    ending = asyncio.Event()

    async def run() -> None:
        async with run_bound(BOUND):
            try:
                await asyncio.Event().wait()
            finally:
                ending.set()
                await asyncio.Event().wait()

    task = asyncio.create_task(run())
    await ending.wait()
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=5)
    assert done
    assert task.cancelled()
