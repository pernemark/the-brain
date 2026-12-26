"""One page of a web source is answered with a line that h11's own pattern needs many seconds for:
the pass goes on and the worker's lease is renewed (criterion 4 of ``docs/work/M12-102.md``).

A static server on loopback, the real worker, PostgreSQL and object store. What is asked is the
order of events and not how long they took: the page behind the slow one is answered only after the
lease was renewed once more. Synthetic pages only.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.web.crawl import Pass
from brain.connectors.web.report_calc import CrawlReport
from brain.core import jobs
from tests.worker.support import until

from .crawl_support import Page
from .sync_support import BOUND, body_of, home, registered_web, rig, rows
from .test_resumed_pass import engine_worker, enqueue_sync, job_state

pytestmark = pytest.mark.anyio

NAMES = ("first", "slow", "behind")
LINE = " " * 78_000 + "a\0"
"""A header's value: 78,000 blanks, a letter and NUL. h11's own pattern holds the loop for about 15
seconds with it, three times the lease."""
LEASE = 5.0
BEAT = 0.5


@dataclass(frozen=True)
class Seen:
    """What one ``sync`` job left behind."""

    state: str
    attempts: int
    pages: Mapping[str, int]  # the pass's own count of its pages by reason
    runs: list[tuple[Any, ...]]
    stored: set[str]
    renewed: bool  # once more after the slow page was answered


async def one_pass(tmp_path: Path, slow: Page, patch: pytest.MonkeyPatch) -> Seen:
    answered, renewed = threading.Event(), threading.Event()
    heartbeat, report = jobs.heartbeat, Pass.report
    reports: list[CrawlReport] = []

    async def beat(*args: Any, **options: Any) -> None:
        after = answered.is_set()
        await heartbeat(*args, **options)
        if after:
            renewed.set()

    def reported(self: Pass) -> CrawlReport:
        reports.append(report(self))
        return reports[-1]

    patch.setattr(jobs, "heartbeat", beat)
    patch.setattr(Pass, "report", reported)
    pages = {"/": home(*NAMES)} | {f"/{name}": body_of(name) for name in NAMES} | {"/slow": slow}
    async with rig(tmp_path, pages=pages) as r:
        serve = r.server.page

        def page(path: str) -> Page | None:
            """In a thread of the server's own."""
            if path == "/behind":
                answered.set()
                renewed.wait(BOUND)
            return serve(path)

        patch.setattr(r.server, "page", page)
        job = await enqueue_sync(r, "m12-102")
        async with engine_worker(r, lease_seconds=LEASE, heartbeat_seconds=BEAT) as task:

            async def done() -> bool:
                assert not task.done(), "the worker stopped early"
                state, attempts = await job_state(r, job)
                return state == "succeeded" or attempts > 1

            await until(done, BOUND)
            state, attempts = await job_state(r, job)
        asked = [request.path for request in r.server.log()]
        assert asked.index("/slow") < asked.index("/behind")
        runs = await rows(r.url, "SELECT status, counts FROM sync_runs")
        stored = {
            str(asset["url"]).removeprefix(r.server.base)
            for asset in (await r.assets()).values()
            if asset["hash"] is not None
        }
        return Seen(state, attempts, reports[-1].counts, runs, stored, renewed.is_set())


async def test_a_line_of_blanks_costs_a_pass_that_page_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = []
    for name, slow in (("plain", body_of("slow")), ("blanks", Page(200, (("a", LINE),), b"x"))):
        (tmp_path / name).mkdir()
        with registered_web(), monkeypatch.context() as patch:
            found.append(await one_pass(tmp_path / name, slow, patch))
    plain, blanks = found
    others = {"/", "/first", "/behind"}
    ran = [("succeeded", {"added": 4, "fetched": 4})]
    assert plain == Seen("succeeded", 1, {}, ran, others | {"/slow"}, True)
    ran = [("succeeded", {"added": 3, "fetched": 3})]
    assert blanks == Seen("succeeded", 1, {"fetch_failed": 1}, ran, others, True)
