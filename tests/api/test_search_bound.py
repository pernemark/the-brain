"""At most ``searches_max`` searches hold a pooled connection at once (M10-13).

``create_app`` with its own pool on real PostgreSQL; both engines are stand-ins that wait for an
event the test sets (``tests/api/bound_support.py``). The numbers in the docstrings are the
acceptance criteria of ``docs/work/M10-13.md``. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from brain.api.snapshot import Connection
from brain.config import Settings
from tests.api.bound_support import Bounded, bounded_world
from tests.api.loop_clock import LoopClock
from tests.api.run_support import UNAVAILABLE_BODY, raw

pytestmark = pytest.mark.anyio

POOL = 4
BOUND = 2  # half of the pool
MARGIN = 5.0  # seconds a loaded machine may take beyond a wait


async def timed(call: Awaitable[httpx.Response]) -> tuple[int, float]:
    started = time.perf_counter()
    response = await call
    return response.status_code, time.perf_counter() - started


@asynccontextmanager
async def world(**settings: Any) -> AsyncIterator[Bounded]:
    async with bounded_world(**{"database_pool_max": POOL, **settings}) as made:
        yield made


async def hold(w: Bounded, count: int = BOUND) -> list[asyncio.Task[httpx.Response]]:
    """``count`` searches, held inside the engines."""
    w.gate.clear()
    before = len(w.inside)
    ids = [f"held-{w.sent}-{number}" for number in range(count)]
    tasks = [asyncio.create_task(w.search(request_id)) for request_id in ids]
    await w.until(lambda: len(w.inside) >= before + count)
    return tasks


async def queued(w: Bounded) -> asyncio.Task[httpx.Response]:
    """One more search, authenticated and then waiting for a slot."""
    calls = w.reads.authenticator.calls
    task = asyncio.create_task(w.search("queued"))
    await w.until(lambda: w.reads.authenticator.calls > calls)
    assert (await w.related()).status_code == 200  # a whole run: the search has had its turns
    assert not task.done()
    return task


async def refused_after(
    clock: LoopClock, waiting: asyncio.Task[httpx.Response], wait: float
) -> httpx.Response:
    """The answer of ``waiting``, a search without a slot: none after half of ``wait`` seconds of
    the loop's clock, and one after all of them. Nothing of the wait is slept."""
    clock.pass_seconds(wait / 2)
    done, _ = await asyncio.wait([waiting], timeout=0.05)
    assert not done
    clock.pass_seconds(wait / 2)
    done, _ = await asyncio.wait([waiting], timeout=MARGIN)
    assert done, "the wait for a slot did not end"
    return waiting.result()


async def full_bound_runs(w: Bounded) -> None:
    tasks = await hold(w)
    w.gate.set()
    assert [response.status_code for response in await asyncio.gather(*tasks)] == [200] * BOUND


async def test_slow_engines_leave_connections_for_other_reads() -> None:
    """1 and 2: eight searches on a pool of four against engines that do not answer."""
    async with world() as w:
        searches = [asyncio.create_task(timed(w.search(f"s{n}"))) for n in range(8)]
        await w.until(lambda: len(w.inside) >= BOUND)
        related = [await timed(w.related()) for _ in range(3)]
        assert [status for status, _ in related] == [200, 200, 200]
        assert w.factory.open == BOUND  # pool max - bound stay free
        done: set[asyncio.Task[tuple[int, float]]] = set()
        pending = set(searches)
        while len(done) < 8 - BOUND:  # the slot wait is 10 / 4 seconds; the hold bound is 10
            ended, pending = await asyncio.wait(
                pending, timeout=10 / 4 + MARGIN, return_when=asyncio.FIRST_COMPLETED
            )
            assert ended
            done |= ended
        assert (len(done), len(pending)) == (8 - BOUND, BOUND)
        assert [task.result()[0] for task in done] == [503] * (8 - BOUND)
        assert (len(w.inside), w.peak) == (BOUND, BOUND)
        w.gate.set()
        assert [status for status, _ in await asyncio.gather(*pending)] == [200] * BOUND
        assert w.factory.open == 0


async def test_never_more_than_the_bound_inside_the_engines() -> None:
    """2 and 3: searches over the bound wait, get a slot in time and are answered."""
    async with world(api_run_timeout_seconds=40) as w:  # wait: 10 s
        first = await hold(w)
        more = [asyncio.create_task(w.search(f"more-{n}")) for n in range(6)]
        await w.until(lambda: w.reads.authenticator.calls == 8)
        w.gate.set()
        responses = await asyncio.gather(*first, *more)
        assert [response.status_code for response in responses] == [200] * 8
        assert (len(w.inside), w.peak) == (8, BOUND)


async def test_a_wait_without_a_slot_is_the_fixed_503(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3 and 8: no connection, no request, the bytes of a failed engine, a quiet log."""
    async with world(api_searches_max=1, api_run_timeout_seconds=40) as w:  # wait: 10 s
        clock = LoopClock(monkeypatch)
        w.gate.set()
        w.documents.failing = w.files.failing = True
        failed = await w.search("same")
        assert (failed.status_code, failed.content) == (503, UNAVAILABLE_BODY)
        w.documents.failing = w.files.failing = False
        held = await hold(w, 1)
        borrowed, requests = w.factory.borrowed, len(w.documents.entered) + len(w.files.entered)
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            calls = w.reads.authenticator.calls
            waiting = asyncio.create_task(w.search("same", text="LEAK-CANARY-M10-13"))
            await w.until(lambda: w.reads.authenticator.calls > calls)
            assert (await w.related()).status_code == 200  # a whole run: it has had its turns
            refused = await refused_after(clock, waiting, 10)
        assert raw(refused) == raw(failed)
        assert w.factory.borrowed == borrowed + 1  # the run of ``related``
        assert len(w.documents.entered) + len(w.files.entered) == requests
        fields = [
            r.__dict__.get("fields") for r in caplog.records if r.name == "brain.api.run_reads"
        ]
        assert fields == [{"error": "SlotsBusy"}]
        for record in (r for r in caplog.records if r.name != "httpx"):  # the test's client
            assert record.exc_info is None
            said = f"{record.getMessage()} {record.__dict__.get('fields')}"
            assert "LEAK-CANARY" not in said, record.name
            assert "alice" not in said, record.name
        w.gate.set()
        assert (await held[0]).status_code == 200


async def test_the_hold_bound_starts_when_the_slot_is_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decision 4: a wait longer than the hold bound does not use the run's time up."""
    async with world(api_searches_max=1, api_run_timeout_seconds=60) as w:  # wait: 15 s
        clock = LoopClock(monkeypatch)
        held = await hold(w, 1)
        w.reads.configure(run_timeout=6.0)
        second = await queued(w)
        clock.pass_seconds(7)  # longer than the bound, and 8 seconds short of the slot wait
        done, _ = await asyncio.wait([second], timeout=0.05)
        assert not done
        w.gate.set()
        assert (await second).status_code == 200
        assert (await held[0]).status_code == 200


class BorrowFailed(Exception):
    pass


@asynccontextmanager
async def no_connection() -> AsyncIterator[Connection]:
    raise BorrowFailed
    yield


async def both(w: Bounded, status: int, **search: Any) -> None:
    responses = await asyncio.gather(*(w.search(**search) for _ in range(BOUND)))
    assert [response.status_code for response in responses] == [status] * BOUND


async def test_a_slot_is_given_back_on_every_path() -> None:
    """4: after each way out, the full bound of searches runs again."""
    async with world(api_run_timeout_seconds=40) as w:  # a queued search waits 10 s
        w.gate.set()
        await both(w, 200)  # success
        await full_bound_runs(w)

        w.gate.set()
        w.documents.failing = w.files.failing = True
        await both(w, 503)  # an engine error
        w.documents.failing = w.files.failing = False
        await full_bound_runs(w)

        factory, timeout = w.factory, w.reads.config.run_timeout
        w.reads.configure(connections=no_connection)
        await both(w, 503)  # a failed borrow
        w.reads.configure(connections=factory)
        await full_bound_runs(w)

        w.gate.clear()
        w.reads.configure(run_timeout=0.5)
        await both(w, 503)  # the hold bound
        w.reads.configure(run_timeout=timeout)
        await full_bound_runs(w)

        unknown = {"Authorization": f"Bearer {w.reads.token('service', 'ghost')}"}
        for _ in range(BOUND):  # a 403 in the run
            refused = await w.client.get("/search", params={"query": "x"}, headers=unknown)
            assert refused.status_code == 403
        await full_bound_runs(w)

        running = await hold(w)  # a cancelled run
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        assert all(task.cancelled() for task in running)
        await w.until(lambda: w.factory.open == 0)
        await full_bound_runs(w)

        running = await hold(w)  # a cancelled wait
        waiting = await queued(w)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        assert waiting.cancelled()
        w.gate.set()
        await asyncio.gather(*running)
        await full_bound_runs(w)


async def test_other_answers_come_at_once_with_every_slot_taken() -> None:
    """5: 400, 401 and 429 do not wait for a slot."""
    limits = {"api_rate_limit_burst": BOUND + 1, "api_rate_limit_per_second": 1e-9}
    async with world(**limits, api_run_timeout_seconds=40) as w:  # a slot wait: 10 s
        held = await hold(w)
        malformed = w.client.get("/search", headers=w.headers())
        anonymous = w.client.get("/search", params={"query": "x"})
        answers = [await timed(malformed), await timed(anonymous), await timed(w.search())]
        assert [status for status, _ in answers] == [400, 401, 429]
        assert all(taken < MARGIN for _, taken in answers)
        w.gate.set()
        assert [r.status_code for r in await asyncio.gather(*held)] == [200] * BOUND


async def test_each_app_has_its_own_bound() -> None:
    """7: ``/related`` takes no slot (1); two apps in one process do not share theirs."""
    async with world(api_searches_max=1) as first, world(api_searches_max=1) as second:
        held = await hold(first, 1)
        other = await hold(second, 1)
        first.gate.set()
        second.gate.set()
        assert [r.status_code for r in await asyncio.gather(*held, *other)] == [200, 200]


@pytest.mark.parametrize(("pool", "default"), [(1, 1), (2, 1), (3, 1), (10, 5)])
def test_the_default_is_half_of_the_pool(pool: int, default: int) -> None:
    """6"""
    assert Settings(database_pool_max=pool).searches_max == default


@pytest.mark.parametrize(
    ("pool", "value", "accepted"),
    [
        (1, 1, True),
        (1, 2, False),
        (2, 1, True),
        (2, 2, False),
        (10, 1, True),
        (10, 9, True),
        (10, 0, False),
        (10, -1, False),
        (10, 10, False),
        (10, 11, False),
        (10, True, False),
    ],
)
def test_a_set_value_leaves_a_connection_free(pool: int, value: Any, accepted: bool) -> None:
    """6"""
    values = {"database_pool_max": pool, "api_searches_max": value}
    if accepted:
        assert Settings.model_validate(values).searches_max == value
    else:
        with pytest.raises(ValidationError):
            Settings.model_validate(values)


def test_the_setting_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_API_SEARCHES_MAX", "3")
    assert Settings().searches_max == 3
