"""A 429 at any request (M06-12 criterion 7: M06-10 criteria 2, 3 and 9). Synthetic.

The engine criteria (M06-10 5 and 6) are in ``test_engine.py``."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from brain.core.connector_api import ItemRef, RateLimited

from .site import (
    GATEWAY,
    CloudTransport,
    Site,
    config,
    connector,
    small_site,
    source,
    transport,
    values,
)

pytestmark = pytest.mark.anyio

CALLS = ("discover", "changes", "fetch", "secured", "group", "role", "project")
REFS = {
    "secured": ItemRef("comment:30004", "ALPHA/ALPHA-4/comment-30004"),
    "group": ItemRef("comment:30002", "ALPHA/ALPHA-1/comment-30002"),
    "role": ItemRef("comment:30003", "ALPHA/ALPHA-3/comment-30003"),
    "project": ItemRef("project:10000", "ALPHA"),
}


def _site() -> Site:
    site = small_site()
    site.api = GATEWAY  # /serverInfo is one of the requests
    site.page = 2
    return site


async def _call(wire: CloudTransport, kind: str, jira: Any = None, sleep: Any = None) -> object:
    jira = jira or (connector() if sleep is None else connector(sleep))
    src = source(wire, config("ALPHA", "BETA", api_base_url=GATEWAY))
    if kind == "discover":
        found = await jira.discover(src)
        return [(i.ref, i.status) for i in found.items]
    if kind == "changes":
        batch = await jira.changes(src, None)
        return [c.external_id for c in batch.changes], batch.next_checkpoint
    if kind == "fetch":
        return (await jira.fetch(src, REFS["group"])).content
    return values(await jira.permissions(src, REFS[kind]))


def _from(first: int, headers: tuple[tuple[str, str], ...]) -> Callable[[int], Any]:
    return lambda number: headers if number >= first else None


def _at(numbers: set[int], wait: int) -> Callable[[int], Any]:
    return lambda number: (("Retry-After", str(wait)),) if number in numbers else None


def _sleeper(slept: list[float]) -> Callable[[float], Awaitable[None]]:
    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    return sleep


async def _requests(kind: str) -> tuple[int, object]:
    site = _site()
    result = await _call(transport(site), kind)
    return site.requests, result


@pytest.mark.parametrize("kind", CALLS)
@pytest.mark.parametrize("header", [True, False], ids=["3600", "none"])
async def test_every_request(kind: str, header: bool) -> None:
    total, _ = await _requests(kind)
    headers = (("Retry-After", "3600"),) if header else ()
    for number in range(1, total + 1):
        site = _site()
        site.throttle = _from(number, headers)
        with pytest.raises(RateLimited) as found:
            await _call(transport(site), kind)
        assert found.value.retry_after == (3600 if header else None)
        assert site.requests == number  # no later request is sent


@pytest.mark.parametrize("kind", CALLS)
@pytest.mark.parametrize(("wait", "slept"), [(0, 1), (1, 1), (60, 60)])
async def test_a_short_wait_is_slept(kind: str, wait: int, slept: int) -> None:
    total, expected = await _requests(kind)
    for number in range(1, total + 1):
        site = _site()
        waits: list[float] = []
        site.throttle = _at({number}, wait)
        assert await _call(transport(site), kind, sleep=_sleeper(waits)) == expected
        assert waits == [slept]


@pytest.mark.parametrize("kind", CALLS)
async def test_the_bounds(kind: str) -> None:
    site = _site()
    waits: list[float] = []
    site.throttle = _at({1}, 61)
    with pytest.raises(RateLimited):
        await _call(transport(site), kind, sleep=_sleeper(waits))
    assert waits == []
    spread = {1, 3, 5, 7}  # the fourth of one call raises, on different requests
    site, waits = _site(), []
    site.throttle = _at(spread, 1)
    with pytest.raises(RateLimited):
        await _call(transport(site), kind, sleep=_sleeper(waits))
    assert len(waits) == 3


async def test_each_call_starts_at_none() -> None:
    site = _site()
    waits: list[float] = []
    jira = connector(_sleeper(waits))
    for _ in range(2):
        first = site.requests + 1
        site.throttle = _at({first, first + 1, first + 2}, 1)
        await _call(transport(site), "role", jira=jira)
    assert len(waits) == 6


async def test_cancelled_while_waiting() -> None:
    site, started = _site(), asyncio.Event()
    site.throttle = _at({1}, 30)

    async def sleep(seconds: float) -> None:
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(_call(transport(site), "discover", sleep=sleep))
    await asyncio.wait_for(started.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize("kind", CALLS)
async def test_nothing_of_the_429_leaks(kind: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    site = _site()
    site.throttle = _from(3, (("Retry-After", "3600"), ("X-Why", "CLOUD-CANARY-429-header")))
    with pytest.raises(RateLimited) as found:
        await _call(transport(site), kind)
    error = found.value
    texts = [str(error), repr(error), repr(error.__cause__), repr(error.__context__)]
    texts += [f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in caplog.records]
    assert not [t for t in texts if "CLOUD-CANARY" in t]
