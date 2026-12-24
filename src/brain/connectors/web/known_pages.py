"""The known pages that an incomplete pass did not reach, asked one by one (M12-53).

A pass that a budget or an unread page cut short has not seen that a page is gone, and a reconcile
deletes what the listing does not name. So each live item of the source that has a revision and that
the pass did not request is read once here, through the pass's own site: the same polite fetcher,
robots rules and limits. The answer is an observation of the pass and means what it means there; its
links are not followed, and a redirect's target is not taken up. What was known before says which
pages to ask for and in which order, and is no evidence of anything.

- **Refused by the rules** (normal form, scope, robots.txt, the trap rules): neither asked nor
  listed, so the reconcile deletes it (decision 2).
- **A failure ends nothing** (decision 3): the page is kept, listed ``skipped`` without a revision,
  and its evidence is unknown. After a back-off the pass first asks again for a page of that host
  that it could read, so neighbouring pages that fail do not give the host up. The rest of a host
  that is given up, or where ``MAX_FAILED_PAGES`` known pages failed, is kept without a request.
- **At most** ``max_pages`` pages and a tenth more of hidden ones (decision 4): first those that
  readers see, in the order of the view, then the hidden ones in random order. The rest is kept
  unasked, with one warning that names the source and the number.

The only module of the package that logs. No address, title or text is in the log.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque
from collections.abc import Callable
from datetime import datetime

from brain.connectors.web import listing_policy, url_policy
from brain.connectors.web.crawl import Pass
from brain.connectors.web.observation_calc import Observations
from brain.connectors.web.page_policy import FAILURES, READABLE, PageOutcome
from brain.connectors.web.site_rules import DISALLOWED, OVER_BUDGET, UNREACHABLE
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

MAX_FAILED_PAGES = 20
UNASKED = "unasked"  # the observation of a page that was not asked for: no outcome, no evidence
_YIELD_EVERY = 100  # pure work on this many addresses, then the event loop gets its turn

logger = logging.getLogger(__name__)


class KnownPages:
    """One run over the known pages of ``source``, after the last step of ``crawl``.

    ``listing`` is what the pass lists, by external id; it is completed and corrected here.
    ``readable`` holds, as text, the pages of each host that the pass could read."""

    def __init__(
        self,
        source: connector_api.Source,
        crawl: Pass,
        observed: Observations,
        listing: dict[str, connector_api.DiscoveredItem],
        readable: dict[str, deque[str]],
        *,
        shuffle: Callable[[list[str]], None],
        wall_clock: Callable[[], datetime],
    ) -> None:
        self._source = source
        self._crawl = crawl
        self._observed = observed
        self._listing = listing
        self._readable = readable
        self._shuffle = shuffle
        self._wall_clock = wall_clock
        self._failed: Counter[str] = Counter()
        self._unasked = 0

    async def run(self, uncrawled: dict[str, connector_api.DiscoveredItem]) -> None:
        """Ask for the pages. Whatever the view holds with a revision leaves ``uncrawled``: it is
        named here or not at all. A view that cannot answer raises before the first request."""
        visible, hidden = await self._view(uncrawled)
        visible = await self._allowed(visible)
        hidden = await self._allowed(hidden)
        self._shuffle(hidden)
        most = self._crawl.max_pages
        used = await self._ask(visible, most)
        await self._ask(hidden, most - used + -(-most // 10))
        if self._unasked:
            fields = {"source_id": str(self._source.id), "count": self._unasked}
            logger.warning("web known pages left unasked", extra={"fields": fields})

    async def _view(
        self, uncrawled: dict[str, connector_api.DiscoveredItem]
    ) -> tuple[list[str], list[str]]:
        """The ids of the known pages the pass did not request: those readers see, the others."""
        visible: list[str] = []
        hidden: list[str] = []
        after: str | None = None
        known = self._source.known
        while page := await known.live_after(after, connector_api.MAX_KNOWN_PAGE):
            for item in page:
                if item.source_revision is None:
                    continue
                uncrawled.pop(item.external_id, None)
                if item.external_id not in self._observed:
                    (hidden if item.evidence_digest is None else visible).append(item.external_id)
            after = page[-1].external_id
        return visible, hidden

    async def _allowed(self, ids: list[str]) -> list[str]:
        """The pages that may be asked for. One on an origin whose rules cannot be known is kept;
        one that the rules refuse is dropped."""
        allowed: list[str] = []
        for number, external_id in enumerate(ids):
            if number % _YIELD_EVERY == 0:
                await asyncio.sleep(0)
            url = url_policy.normalise(external_id, query=self._crawl.query)
            if type(url) is not WebUrl or url.text != external_id:
                continue
            await self._settle(url.host)  # the robots.txt of another origin of the host can fail
            await self._crawl.site.rules.load(url)
            if self._passes(url, self._crawl.admit_known(url)):
                allowed.append(external_id)
        return allowed

    def _passes(self, url: WebUrl, reason: str | None) -> bool:
        if reason == UNREACHABLE:
            self._keep(url, "fetch_failed", "failed")
        elif reason == OVER_BUDGET:
            self._keep(url, OVER_BUDGET, UNASKED)
        return reason is None

    def _keep(self, url: WebUrl, reason: str, kind: str) -> None:
        """List ``url`` without a revision, so that its stored copy stays, and note that this run
        has no evidence for it: ``permissions`` then neither asks for it nor calls it public."""
        self._listing[url.text] = listing_policy.uncrawled(url, reason)
        self._observed.observe(url.text, kind, self._wall_clock(), call=False)

    async def _ask(self, ids: list[str], places: int) -> int:
        """Ask for the pages while there are places, and keep the rest. Returns the places used:
        one for each page asked for, none for a page left out by a failure."""
        used = 0
        rules = self._crawl.site.rules
        ids.reverse()
        while ids:  # an id goes when its page has an entry in the listing
            if len(ids) % _YIELD_EVERY == 0:
                await asyncio.sleep(0)
            url = self._url(ids.pop())
            if self._given_up(url.host):  # neither a request nor a place
                self._keep(url, "fetch_failed", "failed")
                continue
            if used >= places:
                self._keep(url, "page_limit", UNASKED)
                self._unasked += 1
                continue
            await self._settle(url.host)
            await rules.load(url)  # again after its time to live
            if self._given_up(url.host):  # it can have ended just now
                self._keep(url, "fetch_failed", "failed")
            elif self._passes(url, rules.check(url)):
                used += 1
                outcome = await self._read(url)
                if outcome.kind in FAILURES:
                    self._failed[url.host] += 1
                elif outcome.kind in READABLE:
                    self._readable.setdefault(url.host, deque()).append(url.text)
        return used

    def _url(self, text: str) -> WebUrl:
        """The URL of a text that this run has found to be in normal form."""
        url = url_policy.normalise(text, query=self._crawl.query)
        assert type(url) is WebUrl
        return url

    def _given_up(self, host: str) -> bool:
        return self._failed[host] >= MAX_FAILED_PAGES or self._crawl.site.polite.given_up(host)

    async def _settle(self, host: str) -> None:
        """After a back-off, ask again for a page of the host that this run could read. An answer
        sets the fetcher's count back; without such a page the count goes on. A page that a newer
        robots.txt disallows is not asked for and leaves the listing; the next one is taken."""
        pages = self._readable.get(host)
        rules, polite = self._crawl.site.rules, self._crawl.site.polite
        while pages and polite.backoffs(host) and not polite.given_up(host):
            url = self._url(pages[0])
            await rules.load(url)  # again after its time to live, as for a known page
            reason = rules.check(url)
            if reason != DISALLOWED:
                if reason is not None or (await self._read(url)).kind not in READABLE:
                    pages.popleft()
                return
            pages.popleft()
            self._listing.pop(url.text, None)
            self._inherit(self._crawl.forget(url))

    def _inherit(self, heir: tuple[WebUrl, str] | None) -> None:
        """List the page that was a duplicate of one that does not hold its content any more."""
        if heir is not None:
            self._listing[heir[0].text] = listing_policy.available(*heir)

    async def _read(self, url: WebUrl) -> PageOutcome:
        """One request for ``url``; its answer replaces what the listing and this run held."""
        outcome, heir = await self._crawl.ask(url)
        self._observed.observe(url.text, outcome.kind, outcome.observed_at, call=False)
        listed = listing_policy.listing_of(outcome)
        if outcome.kind in FAILURES:
            listed = listing_policy.uncrawled(url, "fetch_failed")
        if listed is None:
            self._listing.pop(url.text, None)
        else:
            self._listing[url.text] = listed
        self._inherit(heir)
        return outcome
