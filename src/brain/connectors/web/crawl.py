"""One crawl pass of a web source (criterion 4 of M04-4).

``Pass.start`` wires the polite fetcher, the robots rules and the frontier (``admit`` is the rules'
check), offers the seeds, reads the sitemaps into a buffer and then offers the buffered entries
(decision 8). Every URL is offered only after ``SiteRules.load`` has seen its origin, so the
frontier's admission never meets an unknown origin. ``Pass.step`` pops one URL, reads it through
``page_read.read_page`` (one request at a time, in pop order: decision 1), classifies it, follows
the links of an HTML item without ``nofollow`` and reports the outcome; ``None`` once the frontier
is empty. A redirect makes the requested URL an alias and offers the final URL, which is read when
it is popped; one to a spelling of the page's own address offers nothing, and neither does one whose
target was refused or too large, which is counted beside ``redirected`` (M12-48). Duplicate content
is decided by first observation in the pass (decision 5), and the links of equal content are
followed once.

A source at the bound takes in no new page (``room``; M12-68): the outcome of one that is left out
is ``silent``, and all else about the pass is as without the bound. So what a step follows and
offers never depends on the catalog, and a replay takes the same steps.

Every URL the pass holds is charged against ``budget_calc`` (decision 9); a URL refused for a
budget cut (``page_limit``, ``too_deep``, ``url_budget``, ``origin_limit``) is retained, up to
``MAX_LISTED_UNCRAWLED``, for ``discover`` to list as ``skipped`` (decision 7).

Between two addresses the event loop gets its turns (``turns``; M12-77). A pass that is cancelled in
one is half done, as one cancelled during a request: it does not go on.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import MappingProxyType

from brain.connectors.web import budget_calc, page_read, url_policy
from brain.connectors.web.budget_calc import UrlBudget
from brain.connectors.web.connector_config_policy import WebSettings
from brain.connectors.web.dedup_calc import ContentIndex
from brain.connectors.web.frontier_calc import Frontier
from brain.connectors.web.page_policy import DELETIONS, REASON_OF, PageOutcome
from brain.connectors.web.page_read import Clocks, PageRead, Site
from brain.connectors.web.query_policy import QueryRules
from brain.connectors.web.report_calc import CrawlReport, build_report
from brain.connectors.web.room import Room
from brain.connectors.web.sitemaps import SITEMAP_DEPTH, SitemapReader, SitemapReport
from brain.connectors.web.turns import Turns
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

# frontier reasons retained for discover; a ``url_budget`` cut is retained where it is made
LISTED_REASONS = frozenset({"page_limit", "too_deep", "origin_limit"})
_SCOPE_REASONS = frozenset({"out_of_scope", "excluded"})


def _now() -> datetime:
    return datetime.now(UTC)


class Pass:
    """One pass over a web source, one step at a time."""

    def __init__(
        self,
        source: connector_api.Source,
        settings: WebSettings,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], datetime] = _now,
    ) -> None:
        if type(source) is not connector_api.Source or type(settings) is not WebSettings:
            raise connector_api.InvalidValue("source must be a Source and settings WebSettings")
        self._source = source
        self._settings = settings
        self._crawl = settings.crawl
        self._clocks = Clocks(clock, sleep, wall_clock)
        self._site: Site | None = None
        self._frontier: Frontier | None = None
        self._sitemap = SitemapReport(MappingProxyType({}), True)
        self.room = Room()  # what the pass may add to its source
        self._index = ContentIndex(self.room.holds, self.room.admit)
        self._budget = UrlBudget()
        self._counts: Counter[str] = Counter()
        self._retained: dict[str, tuple[WebUrl, str]] = {}
        self._admitted = 0
        self.position = 0
        self.turns = Turns()  # for every loop over addresses of the pass

    @property
    def site(self) -> Site:
        if self._site is None:
            raise connector_api.InvalidValue("the pass was not started")
        return self._site

    def _wired(self) -> tuple[Site, Frontier]:
        if self._site is None or self._frontier is None:
            raise connector_api.InvalidValue("the pass was not started")
        return self._site, self._frontier

    async def start(self) -> None:
        """Wire the pass, offer the seeds, then read the sitemaps and offer their entries."""
        if self._site is not None:
            raise connector_api.InvalidValue("the pass was already started")
        await self.room.count(self._source.known, self.turns)
        site = page_read.open_site(self._source, self._settings, self._clocks)
        self._site = site
        self._frontier = Frontier(self._crawl, admit=site.rules.check)
        for seed in self._crawl.seeds:
            await self.turns.give()
            await self._offer(seed, 0)
        buffered: list[tuple[WebUrl, int]] = []
        reader = SitemapReader(
            self._source, self._crawl, self._settings.site, site.rules, site.polite, self.turns
        )
        self._sitemap = await reader.run(self._buffer(buffered))
        for url, cost in buffered:
            await self.turns.give()
            await site.rules.load(url)
            self._settle(url, self._frontier.offer(url, SITEMAP_DEPTH), cost)

    def _buffer(self, into: list[tuple[WebUrl, int]]) -> Callable[[WebUrl, int], str | None]:
        room = self._crawl.max_pages - self._admitted

        def offer(url: WebUrl, depth: int) -> str | None:
            if len(into) >= room:
                return "page_limit"
            cost = budget_calc.charge(url)
            if not self._budget.take(cost):
                self._counts["url_budget"] += 1
                self._retain(url, "url_budget")
                return "page_limit"  # stops the reader: nothing more fits this pass
            into.append((url, cost))
            return None

        return offer

    def _settle(self, url: WebUrl, reason: str | None, cost: int) -> str | None:
        """Keep the charge of an admitted URL; give it back and retain a budget cut otherwise."""
        if reason is None:
            self._admitted += 1
            return None
        self._budget.give_back(cost)
        if reason in LISTED_REASONS:
            self._retain(url, reason)
        return reason

    def _retain(self, url: WebUrl, reason: str) -> None:
        text = url.text
        if text not in self._retained and self._budget.take_listing(budget_calc.charge(url)):
            self._retained[text] = (url, reason)

    async def _offer(self, url: WebUrl, depth: int, requested: WebUrl | None = None) -> str | None:
        """Offer ``url`` (or record the redirect from ``requested`` to it) after loading the
        robots.txt of its origin; a URL out of scope is refused without being held."""
        site, frontier = self._wired()
        if self._crawl.scope.check(url) is not None:
            if requested is not None:
                return frontier.redirected(requested, url)
            return frontier.offer(url, depth)
        cost = budget_calc.charge(url)
        if not self._budget.take(cost):
            self._counts["url_budget"] += 1
            self._retain(url, "url_budget")
            return "url_budget"
        await site.rules.load(url)
        if requested is not None:
            return self._settle(url, frontier.redirected(requested, url), cost)
        return self._settle(url, frontier.offer(url, depth), cost)

    async def step(self) -> PageOutcome | None:
        """Read the next URL of the frontier and return its outcome, or ``None`` when empty. A view
        that cannot answer raises before the URL is taken."""
        _, frontier = self._wired()
        await self.room.look(frontier.waiting())
        popped = frontier.pop()
        if popped is None:
            return None
        url, depth = popped
        self.position += 1
        read = await self._read(url)
        if read.kind == "redirected":
            await self._redirected(url, read)
        revision = page_read.revision_of(read)
        followed = revision is None or self._index.seen(revision)
        first = revision is not None and self._index.observe(url, revision)
        outcome = self._outcome(url, depth, read, revision, first=first)
        self.room.read(url.text)
        if not followed and read.facts is not None:
            if not read.nofollow:
                await self._links(url, depth, read.facts.base, read.facts.links)
            if read.facts.links_truncated:
                self._counts["links_truncated"] += 1
        for kind in (outcome.kind, read.behind):
            reason = None if kind is None else REASON_OF[kind]
            if reason is not None:
                self._counts[reason] += 1
        return outcome

    def _outcome(
        self, url: WebUrl, depth: int, read: PageRead, revision: str | None, *, first: bool
    ) -> PageOutcome:
        """What ``read`` means for the source, which may have no room for the page."""
        text = url.text
        if read.kind == "too_large":  # reported under its marker, so it needs a place too
            self.room.admit(text)
        out = self.room.out(text)
        outcome = page_read.outcome_of(url, depth, read, revision, first=first or out)
        if out or (outcome.kind in DELETIONS and not self.room.live(text)):
            return PageOutcome(url, depth, outcome.kind, outcome.observed_at, silent=True)
        return outcome

    async def _redirected(self, url: WebUrl, read: PageRead) -> None:
        final = read.final
        own = final is not None and final.text == url.text
        if own or read.behind is not None:  # it has nothing to offer (M12-59, M12-48)
            await self.room.moved(url.text, None, waits=False)
            return
        reason = "out_of_scope" if final is None else await self._offer(final, 0, requested=url)
        if reason in _SCOPE_REASONS:
            self._counts["redirect_out_of_scope"] += 1
        waits = final is not None and self._wired()[1].waits(final)
        await self.room.moved(url.text, None if final is None else final.text, waits=waits)

    @property
    def query(self) -> QueryRules:
        return self._crawl.query

    @property
    def max_pages(self) -> int:
        return self._crawl.max_pages

    def admit_known(self, url: WebUrl) -> str | None:
        """``Frontier.admit_known``, after ``SiteRules.load`` has seen the URL's origin."""
        return self._wired()[1].admit_known(url)

    async def ask(self, url: WebUrl) -> tuple[PageOutcome, tuple[WebUrl, str] | None]:
        """Read ``url`` outside the frontier: a known page the pass did not reach, or once more a
        page of this run (M12-53). No link is followed, no redirect's target is offered and nothing
        is counted. The second value is a page, with its revision, that was a duplicate of ``url``
        and is not any more, because ``url`` holds something else now."""
        read = await self._read(url)
        revision = page_read.revision_of(read)
        first, heir = self._index.observe_again(url, revision)
        return self._outcome(url, 0, read, revision, first=first), heir

    def forget(self, url: WebUrl) -> tuple[WebUrl, str] | None:
        """``url`` is no page of this run any more; the second value of ``ask``, if there is one."""
        return self._index.observe_again(url, None)[1]

    async def _read(self, url: WebUrl) -> PageRead:
        return await page_read.read_page(
            self.site, self._settings, url, self._source.limits.max_item_bytes, self._clocks
        )

    async def _links(
        self, page: WebUrl, depth: int, base_text: str | None, links: tuple[str, ...]
    ) -> None:
        base = page
        if base_text is not None:
            resolved = url_policy.normalise(base_text, base=page)
            if type(resolved) is WebUrl:
                base = resolved
        for href in links:
            await self.turns.give()
            link = url_policy.normalise(href, base=base, query=self._crawl.query)
            if type(link) is not WebUrl:
                self._counts["link_invalid"] += 1
                continue
            await self._offer(link, depth + 1)

    def uncrawled(self) -> tuple[tuple[WebUrl, str], ...]:
        """The URLs retained for listing, in refusal order, with their budget-cut reason."""
        return tuple(self._retained.values())

    @property
    def partial(self) -> bool:
        """Whether the pass, so far, did not see the whole site or left a page of it out."""
        return not self.report().complete or self.room.left_out > 0

    def report(self) -> CrawlReport:
        _, frontier = self._wired()
        return build_report(
            (frontier.refused, frontier.complete),
            (self._sitemap.counts, self._sitemap.complete),
            self._counts,
        )
