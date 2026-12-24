"""Reading sitemaps into the frontier (criterion 7 of ``docs/work/M04-3.md``).

``SitemapReader.run(offer)`` finds sitemap locations (configured, then the ``Sitemap`` lines of each
seed's robots.txt), fetches them through the polite fetcher within ``max_sitemaps``, and offers
every listed URL to ``offer`` (``Frontier.offer``) at ``SITEMAP_DEPTH``. A sitemap never widens
scope: a location is fetched only on an origin of an include rule, outside every exclude rule, and
where robots.txt allows it; a listed URL still passes the frontier's own checks. Every location or
URL not taken is counted under one reason of ``SITEMAP_REASONS``, and the report says whether the
read was complete: a reconcile deletes what a complete pass did not find. So a sitemap that is in
scope and that robots.txt allows, but that was not read to its end, makes the read incomplete,
whatever the reason: also when the robots.txt of its origin cannot be read, when it redirects out of
scope, stands in an index below an index, or past the bound of ``Sitemap`` lines in a robots.txt. A
location that is no URL, out of scope or disallowed is refused by a rule and leaves it complete
(``docs/work/M12-53.md``, amendment). Only one document is held in memory at a time; no sitemap text
other than a normalised URL leaves this module. Between two locations the event loop gets its turns
(``turns``).
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from brain.connectors.web import sitemap_policy, url_policy
from brain.connectors.web.config_policy import CrawlConfig
from brain.connectors.web.polite_fetch import HostUnavailable, PoliteFetcher
from brain.connectors.web.site_config_policy import SiteConfig, location_in_scope
from brain.connectors.web.site_rules import OVER_BUDGET, UNREACHABLE, SiteRules
from brain.connectors.web.turns import Turns
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

SITEMAP_DEPTH = 1
MAX_SITEMAP_BYTES = 16 * 1024 * 1024  # M04-4 decision 9 (was 50 MiB in M04-3)
SITEMAP_REASONS = (
    "sitemap_location_refused",
    "sitemap_limit",
    "sitemap_failed",
    "sitemap_too_large",
    "sitemap_invalid",
    "sitemap_nested",
    "sitemap_url_invalid",
    "sitemap_truncated",
)
_INCOMPLETE = frozenset(
    {
        "sitemap_failed",
        "sitemap_too_large",
        "sitemap_limit",
        "sitemap_invalid",
        "sitemap_nested",
        "sitemap_truncated",
    }
)
_ROBOTS_REASONS = {UNREACHABLE: "sitemap_failed", OVER_BUDGET: "sitemap_limit"}


@dataclass(frozen=True)
class SitemapReport:
    """Counts by reason and whether every sitemap was read whole and no URL budget cut it short."""

    counts: Mapping[str, int]
    complete: bool

    def __post_init__(self) -> None:
        if type(self.counts) is not MappingProxyType or type(self.complete) is not bool:
            raise connector_api.InvalidValue("not a sitemap report")


class SitemapReader:
    """One pass over the sitemaps of a web source."""

    def __init__(
        self,
        source: connector_api.Source,
        crawl: CrawlConfig,
        site: SiteConfig,
        rules: SiteRules,
        polite: PoliteFetcher,
        turns: Turns | None = None,
    ) -> None:
        self._source = source
        self._crawl = crawl
        self._site = site
        self._rules = rules
        self._polite = polite
        self._turns = turns or Turns()
        self._counts: Counter[str] = Counter()

    def _location(self, text: str, refused: str = "sitemap_location_refused") -> WebUrl | None:
        url = url_policy.normalise(text, query=self._crawl.query)
        if type(url) is not WebUrl or not location_in_scope(self._crawl.scope, url):
            self._counts[refused] += 1
            return None
        return url

    async def _initial(self) -> list[WebUrl]:
        texts = [url.text for url in self._site.sitemaps]
        origins: set[tuple[str, str, int]] = set()
        if self._site.use_robots_sitemaps:
            for seed in self._crawl.seeds:
                await self._turns.give()
                await self._rules.load(seed)
                origin = (seed.scheme, seed.host, seed.effective_port)
                if origin not in origins:  # its lines once, not once for each seed of it
                    origins.add(origin)
                    texts.extend(self._rules.sitemaps(seed))
                    self._counts["sitemap_limit"] += self._rules.sitemaps_ignored(seed)
        found: dict[str, WebUrl] = {}
        for text in texts:
            await self._turns.give()
            url = self._location(text)
            if url is not None:
                found.setdefault(url.text, url)
        return list(found.values())

    async def _allowed(self, url: WebUrl) -> bool:
        await self._rules.load(url, origin_only=True)
        reason = self._rules.check(url)
        if reason is not None:
            self._counts[_ROBOTS_REASONS.get(reason, "sitemap_location_refused")] += 1
        return reason is None

    async def _fetch(self, url: WebUrl) -> sitemap_policy.Sitemap | None:
        limit = min(MAX_SITEMAP_BYTES, self._source.limits.max_item_bytes)
        try:
            response = await self._polite.get(url, max_bytes=limit)
        except connector_api.ResponseTooLarge:
            self._counts["sitemap_too_large"] += 1
            return None
        except (connector_api.FetchRefused, connector_api.FetchFailed, HostUnavailable):
            self._counts["sitemap_failed"] += 1
            return None
        if response.status != 200:
            self._counts["sitemap_failed"] += 1
            return None
        if response.url != url.text and self._location(response.url, "sitemap_failed") is None:
            return None
        parsed = sitemap_policy.parse(response.content, response.media_type, limit)
        if isinstance(parsed, sitemap_policy.SitemapError):
            self._counts[parsed.reason] += 1
            return None
        if parsed.truncated:
            self._counts["sitemap_truncated"] += 1
        return parsed

    async def _queue_index(
        self,
        parsed: sitemap_policy.Sitemap,
        queue: deque[tuple[WebUrl, bool]],
        seen: set[str],
        fetched: int,
    ) -> None:
        room = max(self._site.max_sitemaps - fetched - len(queue), 0)
        for text in parsed.locations:
            await self._turns.give()
            url = self._location(text)
            if url is None or url.text in seen:
                continue
            if room <= 0:
                self._counts["sitemap_limit"] += 1
                continue
            seen.add(url.text)
            queue.append((url, True))
            room -= 1

    async def _offer(
        self, parsed: sitemap_policy.Sitemap, offer: Callable[[WebUrl, int], str | None]
    ) -> bool:
        """Offer each entry; ``False`` once the frontier says ``page_limit``."""
        for text in parsed.locations:
            await self._turns.give()
            url = url_policy.normalise(text, query=self._crawl.query)
            if type(url) is not WebUrl:
                self._counts["sitemap_url_invalid"] += 1
            elif offer(url, SITEMAP_DEPTH) == "page_limit":
                return False
        return True

    async def run(self, offer: Callable[[WebUrl, int], str | None]) -> SitemapReport:
        """Read every taken sitemap once and offer its URLs, in order (see the module docstring)."""
        queue: deque[tuple[WebUrl, bool]] = deque((url, False) for url in await self._initial())
        seen = {url.text for url, _ in queue}
        fetched = 0
        stopped = False
        while queue and not stopped:
            await self._turns.give()
            url, from_index = queue.popleft()
            if not await self._allowed(url):
                continue
            if fetched >= self._site.max_sitemaps:
                self._counts["sitemap_limit"] += 1
                continue
            fetched += 1
            parsed = await self._fetch(url)
            if parsed is None:
                continue
            if parsed.kind == "urlset":
                stopped = not await self._offer(parsed, offer)
            elif from_index:
                self._counts["sitemap_nested"] += 1
            else:
                await self._queue_index(parsed, queue, seen, fetched)
        complete = not stopped and not any(self._counts[reason] for reason in _INCOMPLETE)
        counts = {
            reason: self._counts[reason] for reason in SITEMAP_REASONS if self._counts[reason]
        }
        return SitemapReport(MappingProxyType(counts), complete)
