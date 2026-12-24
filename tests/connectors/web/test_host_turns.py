"""M12-51 criterion 5: one request at a time for each host in the whole process. Two web sources
on one host take turns, request by request, and each keeps its interval from the end of the last
request of either; what a host's answers cost one source (back-off, giving up) stays with it.

The fetchers run on the replay transport and a virtual clock that both share, so that waits of
minutes take no time. The last test runs two sources through the worker against the local static
server. Synthetic pages only.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
from collections.abc import Coroutine
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.connectors.web.polite_fetch import HostUnavailable
from brain.core import jobs
from brain.core.catalog import sources
from brain.core.fetch_transport import Hop
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport
from tests.worker.support import until

from .crawl_support import Page, html
from .site_support import Rig, ok, rig, status, url
from .sync_support import BOUND, registered_web, rows, web_config
from .sync_support import rig as sync_rig
from .test_resumed_pass import engine_worker

pytestmark = pytest.mark.anyio

SITE, OTHER = "https://site.test", "https://other.test"
ANSWER = 0.5  # virtual seconds a request takes
START = 1000.0


class Time:
    """A virtual clock: ``sleep`` ends when every task waits and it is the next to be due."""

    def __init__(self) -> None:
        self.now = START
        self._sleepers: list[tuple[float, int, asyncio.Future[None]]] = []
        self._order = itertools.count()

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        woken: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self._sleepers, (self.now + seconds, next(self._order), woken))
        await woken

    async def run(self, *work: Coroutine[Any, Any, None]) -> None:
        tasks = [asyncio.create_task(item) for item in work]
        for _turn in range(100_000):
            for _ in range(50):  # let every task reach its next wait
                await asyncio.sleep(0)
            if all(task.done() for task in tasks):
                break
            assert self._sleepers, "every task waits and none sleeps"
            due, _, woken = heapq.heappop(self._sleepers)
            self.now = max(self.now, due)
            if not woken.done():
                woken.set_result(None)
        await asyncio.gather(*tasks)


@dataclass
class Seen:
    """What the two fetchers sent: (source, start, end), in the order the requests ended."""

    spans: list[tuple[str, float, float]] = field(default_factory=list)
    busy: int = 0
    most_at_once: int = 0

    def of(self, who: str) -> list[tuple[str, float, float]]:
        return [span for span in self.spans if span[0] == who]


class Wire(ReplayTransport):
    def __init__(self, who: str, time: Time, seen: Seen, exchanges: list[Exchange]) -> None:
        super().__init__(exchanges)
        self.who, self.time, self.seen = who, time, seen

    async def send(self, hop: Hop) -> Replayed:
        start = self.time.now
        self.seen.busy += 1
        self.seen.most_at_once = max(self.seen.most_at_once, self.seen.busy)
        try:
            await self.time.sleep(ANSWER)
            return await super().send(hop)
        finally:
            self.seen.busy -= 1
            self.seen.spans.append((self.who, start, self.time.now))


def source(who: str, time: Time, seen: Seen, exchanges: list[Exchange], delay: float) -> Rig:
    """A fetcher of its own source, on the shared clock."""
    built = rig(
        exchanges,
        transport=Wire(who, time, seen, exchanges),
        site={"min_delay_seconds": delay, "max_crawl_delay_seconds": 60},
    )
    built.polite._clock = time.clock
    built.polite._sleep = time.sleep
    built.polite._wall_clock = lambda: (
        datetime.fromisoformat("2030-01-01T00:00:00+00:00") + (timedelta(seconds=time.now))
    )
    return built


def pages(host: str, who: str, count: int) -> list[Exchange]:
    return [ok(f"{host}/{who}{n}") for n in range(count)]


async def crawl(built: Rig, addresses: list[Exchange]) -> None:
    for exchange in addresses:
        await built.polite.get(url(exchange.url))


def assert_intervals(seen: Seen, delays: dict[str, float]) -> None:
    for earlier, later in itertools.pairwise(seen.spans):
        assert later[1] - earlier[2] >= delays[later[0]] - 1e-6, (earlier, later)


async def test_two_sources_on_one_host_take_turns() -> None:
    """Mutation: a host's state for each run."""
    time, seen = Time(), Seen()
    a, b = pages(SITE, "a", 6), pages(SITE, "b", 6)
    first, second = source("a", time, seen, a, 1), source("b", time, seen, b, 3)
    await time.run(crawl(first, a), crawl(second, b))
    assert seen.most_at_once == 1
    assert len(seen.spans) == 12
    assert_intervals(seen, {"a": 1, "b": 3})
    assert [span[0] for span in seen.spans[:6]] == ["a", "b"] * 3


async def test_two_hosts_do_not_wait_for_each_other() -> None:
    time, seen = Time(), Seen()
    a, b = pages(SITE, "a", 4), pages(OTHER, "b", 4)
    first, second = source("a", time, seen, a, 10), source("b", time, seen, b, 10)
    await time.run(crawl(first, a), crawl(second, b))
    assert seen.most_at_once == 2
    for who in ("a", "b"):  # as alone: four requests and three intervals
        assert seen.of(who)[-1][2] - START == pytest.approx(4 * ANSWER + 3 * 10)


@pytest.mark.parametrize("first_to_start", ["a", "b"])
async def test_a_short_and_a_long_interval_both_get_on(first_to_start: str) -> None:
    """Mutation: the interval is waited for before the turn is taken."""
    time, seen = Time(), Seen()
    a, b = pages(SITE, "a", 100), pages(SITE, "b", 4)
    work = [crawl(source("a", time, seen, a, 1), a), crawl(source("b", time, seen, b, 60), b)]
    if first_to_start == "b":
        work.reverse()
    await time.run(*work)
    assert_intervals(seen, {"a": 1, "b": 60})
    assert seen.of("b")[-1][2] < seen.of("a")[20][2]  # not put off until the other was done
    assert len(seen.of("a")) == 100


async def test_one_sources_back_off_holds_up_and_gives_up_nothing_of_the_other() -> None:
    """Mutations: the back-off shared; a back-off waited for while the turn is held."""
    time, seen = Time(), Seen()
    refused = f"{SITE}/refused"
    a = [status(refused, 503, (("Retry-After", "200"),), times=10)]
    b = pages(SITE, "b", 8)
    first, second = source("a", time, seen, a, 1), source("b", time, seen, b, 1)
    gave_up: list[float] = []

    async def refused_source() -> None:
        assert (await first.polite.get(url(refused))).status == 503  # three attempts
        with pytest.raises(HostUnavailable):
            await first.polite.get(url(refused))  # the fifth back-off in a row
        gave_up.append(time.now)

    await time.run(refused_source(), crawl(second, b[:5]))
    assert len(seen.of("a")) == 5
    assert seen.of("b")[-1][2] - START < 30  # done while the other waits its 200 seconds
    assert gave_up[0] - START > 600
    await time.run(crawl(second, b[5:]))  # the host is not given up for this source
    assert len(seen.of("b")) == 8


# --- through the worker, against the local server --------------------------------------------

DELAY = 0.2
TOLERANCE = 0.02  # the server takes its times in its own threads


def tree(name: str) -> dict[str, Page]:
    found = {f"/{name}/": html(*(f"/{name}/p{n}" for n in range(4)), title=name)}
    found.update(
        {f"/{name}/p{n}": html(title=f"{name} {n}", body=f"<p>{name} {n}</p>") for n in range(4)}
    )
    return found


async def test_two_sources_synced_at_once_keep_one_request_at_a_time(tmp_path: Path) -> None:
    with registered_web():
        async with sync_rig(tmp_path, pages=tree("one") | tree("two"), delay=0.1) as r:

            def config(name: str) -> dict[str, Any]:
                return web_config(
                    r.server, seeds=[{"url": f"{r.server.base}/{name}/"}], min_delay_seconds=DELAY
                )

            async with await psycopg.AsyncConnection.connect(r.url, autocommit=True) as conn:
                await sources.upsert(
                    conn, name=r.source.name, connector_type="web", config=config("one")
                )
                other = await sources.upsert(
                    conn, name="second", connector_type="web", config=config("two")
                )
                allow = r.settings.fetch_allow[0]
                r.settings = r.settings.model_copy(
                    update={
                        "fetch_allow": [
                            allow.model_copy(update={"sources": [r.source.id, other.id]})
                        ]
                    }
                )
                for source_id in (r.source.id, other.id):
                    await jobs.enqueue(
                        conn, "sync", {"source_id": str(source_id)}, f"sync:{source_id}"
                    )

            async def both_ended() -> bool:
                found = await rows(r.url, "SELECT state FROM jobs WHERE kind = 'sync'")
                return found == [("succeeded",), ("succeeded",)]

            async with engine_worker(r):
                await until(both_ended, BOUND)
            runs = await rows(
                r.url, "SELECT status, started_at, finished_at FROM sync_runs ORDER BY started_at"
            )
            assert [run[0] for run in runs] == ["succeeded", "succeeded"]
            assert runs[1][1] < runs[0][2]  # they ran at once
            assert r.server.most_at_once == 1
            for earlier, later in itertools.pairwise(r.server.spans):
                assert later[1] - earlier[2] >= DELAY - TOLERANCE, (earlier, later)
            paths = [span[0] for span in r.server.spans]
            assert {path.split("/")[1] for path in paths} >= {"one", "two"}
