"""The polite fetcher: the only call of ``Source.fetcher`` in this package (criterion 8 of
``docs/work/M04-3.md``; robots.txt, sitemap and page requests all go through ``get``).

Per host name (whatever the scheme and port): one request in flight in the whole event loop, for
every fetcher there is (two sources on one host take turns, request by request;
``docs/work/M12-51.md`` decision 4). A request takes the host's turn, first come first served,
then waits, then holds the turn until the response or error. It starts at least ``interval``
seconds after the previous one to the host ended, whoever made it, ``interval`` computed when the
request waits (so a ``Crawl-delay`` read from the robots.txt just fetched counts for the very next
request; M04-4 amendment of 2026-12-21). The rest is this fetcher's own: a 429 or 503,
or a time-out or connection failure, is a back-off event that makes the next attempt wait for
``Retry-After`` (or an exponential time), which is not spent holding the turn; a request is tried
``MAX_ATTEMPTS`` times at most; and
after ``MAX_CONSECUTIVE_BACKOFFS`` events in a row, or a ``Retry-After`` above
``MAX_RETRY_AFTER_SECONDS``, the host is given up for the pass (``HostUnavailable``, no fetch).

The clock, the sleep and the wall clock are injected, so tests wait for nothing. Nothing is logged,
and no error carries a URL, a host or a header value.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from weakref import WeakValueDictionary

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


@dataclass(eq=False)
class _Turn:
    """What every fetcher of this event loop knows about a host: whether a request is under way
    (``lock``) and when the last one ended."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_end: float | None = None


# A host's turn lives as long as a fetcher holds it.
_TURNS: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, str], _Turn] = WeakValueDictionary()


def _turn_of(host: str) -> _Turn:
    key = (asyncio.get_running_loop(), host)
    found = _TURNS.get(key)
    if found is None:
        found = _TURNS[key] = _Turn()
    return found


@dataclass
class _Host:
    """What one fetcher knows about a host: its requests in order, and its back-off."""

    turn: _Turn
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_end: float | None = None  # of this fetcher's own requests
    wait: float = 0.0  # a back-off wait, from the end of this fetcher's last request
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

    def backoffs(self, host: str) -> int:
        """The back-off events in a row on ``host`` up to now; an answer sets them back to 0."""
        state = self._hosts.get(host)
        return 0 if state is None else state.backoffs

    def given_up(self, host: str) -> bool:
        state = self._hosts.get(host)
        return state is not None and state.given_up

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
            state = self._hosts[url.host] = _Host(_turn_of(url.host))
        if state.given_up:
            raise HostUnavailable
        async with state.lock:
            for attempt in range(1, MAX_ATTEMPTS + 1):
                if state.given_up:
                    raise HostUnavailable
                await self._back_off_wait(state)
                try:
                    async with state.turn.lock:
                        await self._wait(state, url.host)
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

    async def _back_off_wait(self, state: _Host) -> None:
        """Wait out this fetcher's own back-off, without the host's turn."""
        if state.last_end is None or state.wait <= 0:
            return
        remaining = state.last_end + state.wait - self._clock()
        if remaining > 0:
            await self._sleep(remaining)

    async def _wait(self, state: _Host, host: str) -> None:
        """With the turn: wait until the interval known now has passed since the last request."""
        if state.turn.last_end is None:
            return
        remaining = state.turn.last_end + self._interval(host) - self._clock()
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
            state.last_end = state.turn.last_end = self._clock()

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
