"""The polite fetcher: the only call of ``Source.fetcher`` in this package (criterion 8 of
``docs/work/M04-3.md``; robots.txt, sitemap and page requests all go through ``get``).

Per host name (whatever the scheme and port): one request in flight, under a lock held from the wait
until the response or error; a request starts at least ``interval`` seconds after the previous one
ended, ``interval`` computed when the request waits (so a ``Crawl-delay`` read from the robots.txt
just fetched counts for the very next request; M04-4 amendment of 2026-12-21); a 429 or 503,
or a time-out or connection failure, is a back-off event that makes the next attempt wait for
``Retry-After`` (or an exponential time); a request is tried ``MAX_ATTEMPTS`` times at most; and
after ``MAX_CONSECUTIVE_BACKOFFS`` events in a row, or a ``Retry-After`` above
``MAX_RETRY_AFTER_SECONDS``, the host is given up for the pass (``HostUnavailable``, no fetch).

The clock, the sleep and the wall clock are injected, so tests wait for nothing. Nothing is logged,
and no error carries a URL, a host or a header value.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from brain.connectors.web import politeness_calc
from brain.connectors.web.politeness_calc import (
    MAX_ATTEMPTS,
    MAX_CONSECUTIVE_BACKOFFS,
    MAX_RETRY_AFTER_SECONDS,
)
from brain.connectors.web.site_config_policy import SiteConfig
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

_BACKOFF_STATUSES = frozenset({429, 503})
_BACKOFF_REASONS = frozenset({"timeout", "connect"})


class HostUnavailable(connector_api.ConnectorError):
    """The host is given up for this pass. The text is fixed."""

    reason = "host_unavailable"

    def __init__(self) -> None:
        super().__init__("the host is unavailable for the rest of this pass")


@dataclass
class _Host:
    lock: asyncio.Lock
    last_end: float | None = None
    wait: float = 0.0  # a back-off wait still owed; the interval is added when waiting
    backoffs: int = 0
    given_up: bool = False


def _wall_clock() -> datetime:
    return datetime.now(UTC)


class PoliteFetcher:
    """``get`` is the web connector's only way to the network."""

    def __init__(
        self,
        source: connector_api.Source,
        site: SiteConfig,
        *,
        crawl_delay: Callable[[str], float] = lambda host: 0.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], datetime] = _wall_clock,
    ) -> None:
        if type(source) is not connector_api.Source or type(site) is not SiteConfig:
            raise connector_api.InvalidValue("source must be a Source and site a SiteConfig")
        self._source = source
        self._site = site
        self._crawl_delay = crawl_delay
        self._clock = clock
        self._sleep = sleep
        self._wall_clock = wall_clock
        self._hosts: dict[str, _Host] = {}

    @property
    def user_agent(self) -> str:
        """The fetch layer's ``User-Agent`` (``Fetcher.user_agent``)."""
        return self._source.fetcher.user_agent

    def _interval(self, host: str) -> float:
        return politeness_calc.interval(
            self._site.min_delay_seconds,
            self._crawl_delay(host),
            self._site.max_crawl_delay_seconds,
        )

    async def get(
        self,
        url: WebUrl,
        *,
        accept: str | None = None,
        max_bytes: int | None = None,
        max_redirects: int | None = None,
    ) -> connector_api.HttpResponse:
        """One GET with its politeness rules; ``HostUnavailable`` when the host is given up."""
        if type(url) is not WebUrl:
            raise connector_api.InvalidValue("url must be a WebUrl")
        state = self._hosts.get(url.host)
        if state is None:
            state = self._hosts[url.host] = _Host(asyncio.Lock())
        if state.given_up:
            raise HostUnavailable
        async with state.lock:
            for attempt in range(1, MAX_ATTEMPTS + 1):
                if state.given_up:
                    raise HostUnavailable
                await self._wait(state, url.host)
                try:
                    response = await self._request(state, url, accept, max_bytes, max_redirects)
                except connector_api.FetchFailed as failure:
                    if failure.reason not in _BACKOFF_REASONS:
                        raise
                    self._backoff(state, url.host, None)
                    if attempt == MAX_ATTEMPTS:
                        raise
                    continue
                if response.status not in _BACKOFF_STATUSES:
                    state.backoffs = 0
                    state.wait = 0.0
                    return response
                value = response.header("retry-after")
                asked = (
                    None
                    if value is None
                    else politeness_calc.retry_after(value, self._wall_clock())
                )
                self._backoff(state, url.host, asked)
                if attempt == MAX_ATTEMPTS:
                    return response
            raise AssertionError("unreachable")  # pragma: no cover

    async def _wait(self, state: _Host, host: str) -> None:
        """Wait until the interval known now (or a longer back-off wait) has passed."""
        if state.last_end is None:
            return
        remaining = state.last_end + max(self._interval(host), state.wait) - self._clock()
        if remaining > 0:
            await self._sleep(remaining)

    async def _request(
        self,
        state: _Host,
        url: WebUrl,
        accept: str | None,
        max_bytes: int | None,
        max_redirects: int | None,
    ) -> connector_api.HttpResponse:
        try:
            return await self._source.fetcher.get(
                url.text, accept=accept, max_bytes=max_bytes, max_redirects=max_redirects
            )
        finally:
            state.last_end = self._clock()

    def _backoff(self, state: _Host, host: str, asked: float | None) -> None:
        """Count a back-off event; give the host up or set the wait before the next attempt."""
        state.backoffs += 1
        delay = self._interval(host)
        if (asked is not None and asked > MAX_RETRY_AFTER_SECONDS) or (
            state.backoffs >= MAX_CONSECUTIVE_BACKOFFS
        ):
            state.given_up = True
            raise HostUnavailable
        if asked is None:
            asked = politeness_calc.backoff(delay, state.backoffs)
        state.wait = max(delay, asked)
