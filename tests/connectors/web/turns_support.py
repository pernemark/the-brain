"""Helpers of the tests of the turns in the web connector (``docs/work/M12-77.md`` criteria 4 to 8).

A turn is one round of the event loop. ``costly`` gives one of the connector's functions a cost for
each call, and writes it down; ``between_turns`` counts how many such calls lie between two rounds.
The sites have a hundred entries that make no request, one for each place where the connector goes
through addresses. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from brain.connectors.web import budget_calc, listing_policy, turns, url_policy
from brain.connectors.web.site_rules import SiteRules
from brain.core import connector_api

from .crawl_support import SITE, Page, Web, html, status, text, web
from .known_support import ChangingTransport, changing, sitemap, sitemap_index

ENTRIES = 100
AWAY = "https://away.test"  # no rule includes it, so nothing on it is asked for
Run = Callable[[Web], Awaitable[object]]
Patched = tuple[Any, str]
NORMALISE: Patched = (url_policy, "normalise")
CHECK: Patched = (SiteRules, "check")
LOAD: Patched = (SiteRules, "load")
LISTED: Patched = (listing_policy, "uncrawled")
COUNTED: Patched = (budget_calc, "charge_known")


async def begin(w: Web) -> None:
    """The start of a pass."""
    await w.crawl().start()


async def crawl(w: Web) -> None:
    """The start of a pass and its first page."""
    one = w.crawl()
    await one.start()
    await one.step()


async def discover(w: Web) -> connector_api.Discovery:
    return await w.connector().discover(w.source)


@dataclass(frozen=True)
class Place:
    """One place where the connector goes through addresses: a site, what is run over it, and the
    function that each entry there calls."""

    site: Callable[[], Web]
    run: Run
    entry: Patched


def _site(pages: dict[str, Page], robots: str = "Allow: /", **config: Any) -> Web:
    whole = {"/": html(title="Home"), "/robots.txt": text(f"User-agent: *\n{robots}\n")} | pages
    return web({SITE + path: page for path, page in whole.items()}, config)


def _paths(name: str) -> list[str]:
    return [f"/{name}{n:03d}" for n in range(ENTRIES)]


def _seeds(*, sitemaps: bool) -> Web:
    seeds = [{"url": SITE + path} for path in _paths("s")]
    return _site({}, "Disallow: /", seeds=seeds, use_robots_sitemaps=sitemaps)


def _entries(robots: str) -> Web:
    maps = [{"url": f"{SITE}/map.xml"}]
    return _site({"/map.xml": sitemap(*_paths("e"))}, robots, sitemaps=maps)


def _index(host: str, robots: str = "Allow: /") -> Web:
    listed = [f"<sitemap><loc>{host}{path}</loc></sitemap>" for path in _paths("i")]
    page = sitemap_index()
    body = page.body.replace(b"</sitemapindex>", "".join(listed).encode() + b"</sitemapindex>")
    maps = [{"url": f"{SITE}/map.xml"}]
    return _site(
        {"/map.xml": Page(200, page.headers, body)}, robots, sitemaps=maps, max_sitemaps=200
    )


def _known(names: list[str], robots: str = "Allow: /", max_pages: int = 5) -> Web:
    pages = {"/": html("/cut"), "/cut": html("/cut2")} | {path: html(title=path) for path in names}
    w = _site(pages, robots, max_depth=0, max_pages=max_pages)
    w.view.add(*(SITE + path for path in names))
    return w


def _back_off() -> Web:
    """A hundred pages of the pass that a newer robots.txt disallows, then a page that fails."""
    read = _paths("p")
    pages = {"/": html(*read)} | {path: html("/deep", title=path) for path in read}
    late = ["/z1", "/z2", "/z3"]
    pages |= {"/z1": html(title="Z"), "/z2": status(503), "/z3": html(title="Z3")}
    served = {SITE + path: page for path, page in pages.items()}
    w = web(served, {"max_depth": 1}, transport_type=ChangingTransport)
    w.view.add(*(SITE + path for path in late))

    def a_day_later() -> None:
        w.clock.wall += timedelta(hours=25)
        w.transport.pages[f"{SITE}/robots.txt"] = text("User-agent: *\nDisallow: /p\nDisallow: /$")

    changing(w).before[f"{SITE}/z1"] = a_day_later
    return w


PLACES: dict[str, Place] = {
    "known pages that are counted": Place(lambda: _known(_paths("k")), begin, COUNTED),
    "links": Place(lambda: _site({"/": html(*(AWAY + p for p in _paths("l")))}), crawl, NORMALISE),
    "links that robots.txt disallows": Place(
        lambda: _site({"/": html(*_paths("l"))}, "Disallow: /l"), crawl, CHECK
    ),
    "seeds": Place(lambda: _seeds(sitemaps=False), begin, CHECK),
    "seeds, for their Sitemap lines": Place(lambda: _seeds(sitemaps=True), begin, LOAD),
    "Sitemap lines": Place(
        lambda: _site({}, "\n".join(f"Sitemap: {AWAY}{path}" for path in _paths("m"))),
        begin,
        NORMALISE,
    ),
    "entries of a sitemap, as read": Place(lambda: _entries("Allow: /"), begin, NORMALISE),
    "entries of a sitemap, taken": Place(lambda: _entries("Allow: /"), begin, CHECK),
    "entries of a sitemap, refused": Place(lambda: _entries("Disallow: /e"), begin, CHECK),
    "entries of an index": Place(lambda: _index(AWAY), begin, NORMALISE),
    "sitemaps that robots.txt disallows": Place(lambda: _index(SITE, "Disallow: /i"), begin, CHECK),
    "addresses that a limit cut": Place(
        lambda: _site({"/": html(*_paths("d"))}, max_depth=0), discover, LISTED
    ),
    "known pages that the rules refuse": Place(
        lambda: _known(_paths("k"), "Disallow: /k"), discover, CHECK
    ),
    "known pages without a place": Place(lambda: _known(_paths("k")), discover, NORMALISE),
    "known pages that a newer robots.txt disallows": Place(_back_off, discover, CHECK),
}


def costly(patch: pytest.MonkeyPatch, entry: Patched, cost: Callable[[], None]) -> list[int]:
    """Each call of the function costs ``cost()``. The list grows by one with each call."""
    owner, name = entry
    whole = getattr(owner, name)
    calls: list[int] = []

    def pay() -> None:
        calls.append(len(calls))
        cost()

    @functools.wraps(whole)
    def paid(*args: Any, **kwargs: Any) -> Any:
        pay()
        return whole(*args, **kwargs)

    @functools.wraps(whole)
    async def paid_and_awaited(*args: Any, **kwargs: Any) -> Any:
        pay()
        return await whole(*args, **kwargs)

    patch.setattr(owner, name, paid_and_awaited if asyncio.iscoroutinefunction(whole) else paid)
    return calls


@asynccontextmanager
async def between_turns(calls: list[int]) -> AsyncIterator[list[int]]:
    """How many calls lie between two rounds of the event loop, as a task sees it that asks for a
    round again and again."""
    found: list[int] = []
    seen = 0

    def look() -> None:
        nonlocal seen
        found.append(len(calls) - seen)
        seen = len(calls)

    async def watch() -> None:
        while True:
            look()
            await asyncio.sleep(0)

    task = asyncio.create_task(watch())
    await asyncio.sleep(0)
    try:
        yield found
        look()
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class Loop:
    """The clock of the turns and their ``sleep``, in the test's hand. The clock stands still, moves
    by ``each_reading`` whenever it is read, or is moved with ``add``; a turn takes ``each_turn``.
    ``in_turn`` is called while the connector waits in a turn."""

    def __init__(self, patch: pytest.MonkeyPatch, *, each_reading: float = 0, each_turn: float = 0):
        self.now = 0.0
        self.turns = 0
        self.each_reading = each_reading
        self.each_turn = each_turn
        self.in_turn: Callable[[], None] = lambda: None
        patch.setattr(turns, "monotonic", self._read)
        patch.setattr(turns, "asyncio", SimpleNamespace(sleep=self._sleep))

    def add(self, seconds: float) -> None:
        self.now += seconds

    def _read(self) -> float:
        self.now += self.each_reading
        return self.now

    async def _sleep(self, seconds: float) -> None:
        assert seconds == 0
        self.turns += 1
        self.now += self.each_turn
        self.in_turn()
        await asyncio.sleep(0)
