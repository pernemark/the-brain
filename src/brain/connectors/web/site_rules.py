"""robots.txt per origin for one crawl pass (criterion 5 of ``docs/work/M04-3.md``).

``load(url)`` fetches ``<origin>/robots.txt`` through the polite fetcher once per origin (again
after ``ROBOTS_TTL``) and keeps the rules for the crawler's product token; ``check(url)`` is the
frontier's admission callback. At most ``MAX_ORIGINS`` origins and ``ROBOTS_PASS_BYTES`` of
robots.txt bodies are parsed per pass (M04-4 decision 9): an origin past either bound is
``origin_limit``, and a body that would pass the remainder is dropped before parsing. A file whose
rules for the crawler are past ``MAX_ROBOTS_WILDCARD_CHARS`` cannot be used, like one that ``parse``
refuses (M12-77): its origin is ``robots_unreachable``, and ``over_bound`` counts it. Every
failure to learn the rules is complete disallow (D5): the table of the work file maps each status
and error, and only a 404 (or another 4xx that is not 401, 403 or 429) means that nothing is
disallowed. No robots text leaves this module: a reason code
or a ``Sitemap`` line (text, normalised by the caller) is all it gives out.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from brain.connectors.web import robots_policy
from brain.connectors.web.config_policy import CrawlConfig
from brain.connectors.web.polite_fetch import HostUnavailable, PoliteFetcher
from brain.connectors.web.robots_policy import MAX_ROBOTS_BYTES, Rules
from brain.connectors.web.site_config_policy import SiteConfig, location_in_scope
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

ROBOTS_TTL = timedelta(hours=24)
MAX_ORIGINS = 200
ROBOTS_PASS_BYTES = 4 * 1024 * 1024
ROBOTS_REDIRECTS = 5
DISALLOWED = "robots_disallowed"
UNREACHABLE = "robots_unreachable"
OVER_BUDGET = "origin_limit"
_Origin = tuple[str, str, int]


@dataclass(frozen=True)
class _Entry:
    loaded_at: datetime
    verdict: str | None  # None: the rules decide; else the reason code of complete disallow
    rules: Rules
    sitemaps: tuple[str, ...]
    sitemaps_ignored: int = 0  # the lines past ``MAX_ROBOTS_SITEMAPS``


def _now() -> datetime:
    return datetime.now(UTC)


def _origin(url: WebUrl) -> _Origin:
    return (url.scheme, url.host, url.effective_port)


class SiteRules:
    """The robots.txt rules of the origins seen in one pass."""

    def __init__(
        self,
        source: connector_api.Source,
        crawl: CrawlConfig,
        site: SiteConfig,
        polite: PoliteFetcher,
        *,
        wall_clock: Callable[[], datetime] = _now,
    ) -> None:
        self._source = source
        self._crawl = crawl
        self._site = site
        self._polite = polite
        self._wall_clock = wall_clock
        self._token = robots_policy.product_token(polite.user_agent)
        self._entries: dict[_Origin, _Entry] = {}
        self._over: set[_Origin] = set()
        self._locks: dict[_Origin, asyncio.Lock] = {}
        self._parsed_bytes = 0
        self._over_bound: set[_Origin] = set()

    @property
    def over_bound(self) -> int:
        """How many origins had a robots.txt past ``MAX_ROBOTS_WILDCARD_CHARS``."""
        return len(self._over_bound)

    async def load(self, url: WebUrl, *, origin_only: bool = False) -> None:
        """Make sure the rules of the URL's origin are known (see the module docstring).
        ``origin_only`` judges scope by the origin alone (for a sitemap location)."""
        if type(url) is not WebUrl:
            raise connector_api.InvalidValue("url must be a WebUrl")
        if origin_only:
            if not location_in_scope(self._crawl.scope, url):
                return
        elif self._crawl.scope.check(url) is not None:
            return
        key = _origin(url)
        if self._fresh(key):
            return
        if key not in self._entries and (key in self._over or len(self._entries) >= MAX_ORIGINS):
            self._over.add(key)
            return
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            if not self._fresh(key):
                self._entries[key] = await self._fetch(url)

    def _fresh(self, key: _Origin) -> bool:
        entry = self._entries.get(key)
        return entry is not None and self._wall_clock() - entry.loaded_at < ROBOTS_TTL

    async def _fetch(self, url: WebUrl) -> _Entry:
        robots = WebUrl(url.scheme, url.host, url.port, "/robots.txt", None)
        limit = min(MAX_ROBOTS_BYTES, self._source.limits.max_item_bytes)
        try:
            response = await self._polite.get(
                robots, max_bytes=limit, max_redirects=ROBOTS_REDIRECTS
            )
        except (
            connector_api.FetchRefused,
            connector_api.FetchFailed,
            HostUnavailable,
        ):
            return self._entry(UNREACHABLE)
        status = response.status
        if 200 <= status < 300:
            size = len(response.content)
            if self._parsed_bytes + size > ROBOTS_PASS_BYTES:
                return self._entry(OVER_BUDGET)
            self._parsed_bytes += size
            parsed = robots_policy.parse(response.content)
            if parsed.unusable:
                return self._entry(UNREACHABLE)
            rules = parsed.rules_for(self._token)
            if rules.over_bound:  # not ``deny_all``: the site did not ask for that (M12-77)
                self._over_bound.add(_origin(url))
                return self._entry(UNREACHABLE)
            return _Entry(self._wall_clock(), None, rules, parsed.sitemaps, parsed.sitemaps_ignored)
        if status in (401, 403):
            return self._entry(DISALLOWED)
        if 400 <= status < 500 and status != 429:
            return self._entry(None)
        return self._entry(UNREACHABLE)

    def _entry(self, verdict: str | None) -> _Entry:
        return _Entry(self._wall_clock(), verdict, Rules(), ())

    def check(self, url: WebUrl) -> str | None:
        """``None`` when the rules allow ``url``, else ``robots_disallowed``, ``robots_unreachable``
        or ``origin_limit``. An origin that ``load`` never saw is a programming error."""
        if type(url) is not WebUrl:
            raise connector_api.InvalidValue("url must be a WebUrl")
        key = _origin(url)
        entry = self._entries.get(key)
        if entry is None:
            if key in self._over:
                return OVER_BUDGET
            raise connector_api.InvalidValue("the origin's robots.txt was not loaded")
        if entry.verdict is not None:
            return entry.verdict
        return None if entry.rules.allows(url) else DISALLOWED

    def crawl_delay(self, host: str) -> float:
        """The largest crawl delay of the loaded origins on ``host``, at most the cap, or 0."""
        cap = self._site.max_crawl_delay_seconds
        delays = [
            min(entry.rules.delay or 0.0, cap)
            for (_, name, _), entry in self._entries.items()
            if name == host and entry.verdict is None
        ]
        return max(delays, default=0.0)

    def sitemaps(self, origin_of: WebUrl) -> tuple[str, ...]:
        """The ``Sitemap`` lines of the robots.txt of ``origin_of``'s origin."""
        if type(origin_of) is not WebUrl:
            raise connector_api.InvalidValue("origin_of must be a WebUrl")
        entry = self._entries.get(_origin(origin_of))
        return () if entry is None else entry.sitemaps

    def sitemaps_ignored(self, origin_of: WebUrl) -> int:
        """How many ``Sitemap`` lines of that robots.txt ``sitemaps`` leaves out, past its bound."""
        if type(origin_of) is not WebUrl:
            raise connector_api.InvalidValue("origin_of must be a WebUrl")
        entry = self._entries.get(_origin(origin_of))
        return 0 if entry is None else entry.sitemaps_ignored
