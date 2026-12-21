"""Concurrent guesses on one key never outrun the failure bucket (M12-10 criterion 5, Security
review B1 of PR #163). Through ``read_in_run`` on real PostgreSQL; the clock is injected.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from brain.config import Settings
from brain.core.identity import AuthenticationFailed, Caller
from tests.api.limit_support import TOO_MANY_BODY, limited

pytestmark = pytest.mark.anyio

FAILURE_BURST = 10  # the default
FAILURE_RATE = 0.2  # the default


class Gated:
    """Refuses every credential, but only once the test releases it. Records each call while
    blocked."""

    def __init__(self) -> None:
        self.calls = 0
        self.release = asyncio.Event()

    async def authenticate(self, credentials: str) -> Caller:
        self.calls += 1
        await self.release.wait()
        raise AuthenticationFailed("authentication failed")


async def _settled(tasks: list[asyncio.Task[httpx.Response]], gate: Gated, calls: int) -> None:
    for _ in range(1000):
        if gate.calls >= calls or all(task.done() for task in tasks):
            return
        await asyncio.sleep(0)


async def test_forty_concurrent_guesses_reach_the_adapter_at_most_ten_times(db_url: str) -> None:
    gate = Gated()
    settings = Settings(api_rate_limit_burst=1000)
    harness = limited(db_url, settings, authenticator=gate)
    tasks = [asyncio.create_task(harness.get(token=f"wrong-{i}")) for i in range(40)]
    await _settled(tasks, gate, 40)
    for _ in range(50):  # let every refused request finish
        await asyncio.sleep(0)
    assert gate.calls == FAILURE_BURST
    refused = [task for task in tasks if task.done()]
    assert len(refused) == 30
    assert all(task.result().status_code == 429 for task in refused)
    assert all(task.result().content == TOO_MANY_BODY for task in refused)
    assert harness.connections.borrowed == 0
    gate.release.set()
    answered = await asyncio.gather(*tasks)
    assert sorted(r.status_code for r in answered) == [401] * 10 + [429] * 30
    # One failure token later, exactly one more guess reaches the adapter.
    harness.clock.advance(1 / FAILURE_RATE)
    more = [asyncio.create_task(harness.get(token="wrong-again")) for _ in range(5)]
    statuses = sorted(r.status_code for r in await asyncio.gather(*more))
    assert statuses == [401] + [429] * 4
    assert gate.calls == FAILURE_BURST + 1


async def test_a_scripted_minute_never_exceeds_burst_plus_rate_times_elapsed(db_url: str) -> None:
    gate = Gated()
    gate.release.set()
    settings = Settings(api_rate_limit_burst=1000, api_rate_limit_per_second=100)
    harness = limited(db_url, settings, authenticator=gate)
    elapsed = 0.0
    while elapsed <= 60.0:
        burst = [asyncio.create_task(harness.get(token="wrong")) for _ in range(20)]
        await asyncio.gather(*burst)
        assert gate.calls <= FAILURE_BURST + FAILURE_RATE * elapsed
        harness.clock.advance(1.5)
        elapsed += 1.5
    # The bound is reached, not just respected: the limit is not stricter than configured.
    assert gate.calls >= FAILURE_BURST + int(FAILURE_RATE * (elapsed - 1.5))
