"""What each process has around the loop of the requests (M13-22, amendment, point 1), and the last
request that was done before a time (decision 2). Real PostgreSQL for the second. Synthetic data."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from brain.config import Settings
from brain.core import operator_request_process as process
from brain.core.operator_request_loop import RequestLoop
from brain.core.operator_request_process import Own
from brain.core.operator_request_reads import last_done
from tests.core.operator_request_support import AConn, one, put, update

pytestmark = pytest.mark.anyio

COUNT = {"action": "count_purge"}
CHECK = {"action": "check_content_store"}
BOUND = 60.0


async def nothing(*_: object) -> str | None:
    return None


class Loop:
    """What the loop does when it is told to stop, and before."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.go = asyncio.Event()
        self.error: Exception | None = None
        self.cancelled = asyncio.Event()

        async def run(loop: RequestLoop) -> None:
            try:
                await self.go.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            if self.error is not None:
                raise self.error

        monkeypatch.setattr(RequestLoop, "run", run)

    def started(self, stop: asyncio.Event, seconds: float) -> tuple[asyncio.Task[bool], list[Any]]:
        crashes: list[Any] = []
        running = process.run(
            Own(Settings()),
            "runner",
            stop,
            carry_out=nothing,
            stop_seconds=seconds,
            crashed=crashes.append,
        )
        return asyncio.create_task(running), crashes


async def test_an_end_within_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    loop, stop = Loop(monkeypatch), asyncio.Event()
    task, crashes = loop.started(stop, 10 * BOUND)
    stop.set()
    loop.go.set()
    assert await asyncio.wait_for(task, BOUND) is True
    assert crashes == []


async def test_what_does_not_end_is_left_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    loop, stop = Loop(monkeypatch), asyncio.Event()
    task, crashes = loop.started(stop, 0.01)
    for _ in range(10):  # nothing ends it before the stop
        await asyncio.sleep(0)
    assert not task.done()
    stop.set()
    assert await asyncio.wait_for(task, BOUND) is False
    await asyncio.wait_for(loop.cancelled.wait(), BOUND)
    assert crashes == []


async def test_an_error_of_the_loop_goes_to_whoever_started_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop, stop = Loop(monkeypatch), asyncio.Event()
    loop.error = RuntimeError("synthetic")
    task, crashes = loop.started(stop, BOUND)
    loop.go.set()
    while not crashes:
        await asyncio.sleep(0)
    assert crashes == [loop.error]
    assert not task.done()  # whoever started it says what follows
    stop.set()
    assert await asyncio.wait_for(task, BOUND) is True


async def test_secret_files_are_read_in_one_thread_of_its_own() -> None:
    own = Own(Settings())
    names = [await own.files.run(lambda: threading.current_thread().name) for _ in range(2)]
    assert len(set(names)) == 1
    assert threading.current_thread().name not in names


# --- the last one that was done ------------------------------------------------------------------


async def test_the_last_request_that_was_done_before_a_time(requests_conn: AConn) -> None:
    conn = requests_conn

    async def ended(state: str, ago: int, *steps: dict[str, Any]) -> int:
        """One that ended so many minutes ago."""
        given: dict[str, Any] = {"performer": "runner", "needs_person": False}
        number = await put(conn, "running", steps=list(steps), asked="3 hours", **given)
        code = None if state == "done" else "no_window"
        then = "finished_at = now() - make_interval(mins => %s)"
        await update(conn, number, f"state = %s, failed_code = %s, {then}", state, code, ago)
        return number

    async def last(ago: int) -> int | None:
        before = await one(conn, "SELECT now() - make_interval(mins => %s)", ago)
        found = await last_done(conn, "count_purge", before)
        return None if found is None else found.number

    assert await last(0) is None
    first = await ended("done", 60, COUNT)
    second = await ended("done", 30, COUNT)
    await ended("done", 40, COUNT)  # it ended before the one above, whatever its number
    await ended("failed", 20, COUNT)
    await ended("done", 10, CHECK)
    await ended("done", 5, COUNT, CHECK)  # its first report is not all that it says
    await put(conn, "queued", steps=[COUNT], performer="runner", needs_person=False)
    assert [await last(ago) for ago in (0, 29)] == [second, second]
    assert await last(30) != second  # one that ended at that very time does not count
    assert await last(59) == first
    assert await last(60) is None
    assert await last(61) is None
