"""Helpers of the M04-3 tests: a synthetic site on the replay fetcher and a fake clock.

Every host is under ``.test`` (RFC 6761); nothing here opens a socket. ``Rig`` wires the real
``PoliteFetcher``, ``SiteRules`` and ``SitemapReader`` over a ``ReplayTransport``, with a clock that
a recording ``sleep`` advances, so no test waits.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from brain.connectors.web.config_policy import CrawlConfig, parse_config
from brain.connectors.web.polite_fetch import PoliteFetcher
from brain.connectors.web.site_config_policy import SiteConfig, parse_site_config
from brain.connectors.web.site_rules import SiteRules
from brain.connectors.web.sitemaps import SitemapReader
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core.fetch_adapters import Hop
from brain.testing.fake_connector import make_source
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport, replay_fetcher

START = datetime(2026, 1, 1, tzinfo=UTC)
SITE = "https://site.test"


def url(raw: str) -> WebUrl:
    result = normalise(raw)
    assert isinstance(result, WebUrl), raw[:80]
    return result


def ok(
    address: str, body: bytes | str = b"", content_type: str | None = None, times: int = 1
) -> Exchange:
    headers = (("Content-Type", content_type),) if content_type else ()
    data = body.encode() if isinstance(body, str) else body
    return Exchange("GET", address, 200, headers, data, times=times)


def status(
    address: str,
    code: int,
    headers: tuple[tuple[str, str], ...] = (),
    body: bytes = b"",
    times: int = 1,
) -> Exchange:
    return Exchange("GET", address, code, headers, body, times=times)


def robots(body: bytes | str, host: str = SITE) -> Exchange:
    return ok(f"{host}/robots.txt", body, "text/plain")


def xml(address: str, body: bytes | str) -> Exchange:
    return ok(address, body, "application/xml")


def urlset(*locations: str) -> str:
    entries = "".join(f"<url><loc>{loc}</loc></url>" for loc in locations)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'
    )


def index(*locations: str) -> str:
    entries = "".join(f"<sitemap><loc>{loc}</loc></sitemap>" for loc in locations)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</sitemapindex>'
    )


class FakeClock:
    """A monotonic clock that only ``sleep`` advances, and the wall clock of the same instant."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []
        self.wall = START

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        self.wall += timedelta(seconds=seconds)

    def wall_clock(self) -> datetime:
        return self.wall


def crawl_config(**settings: object) -> CrawlConfig:
    base: dict[str, object] = {
        "seeds": [{"url": f"{SITE}/"}],
        "include": [{"host": "site.test"}],
    }
    return parse_config(base | settings)


@dataclass
class ScriptedTransport(ReplayTransport):
    """A replay transport that can fail on cue, runs a callback per request and counts requests in
    flight (every request yields to the event loop, so concurrent callers interleave)."""

    failures: list[Exception] = field(default_factory=list)
    on_send: Callable[[], None] | None = None
    calls: int = 0
    in_flight: int = 0
    max_in_flight: int = 0

    async def send(self, hop: Hop) -> Replayed:
        self.calls += 1
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0)
            if self.on_send is not None:
                self.on_send()
            if self.failures:
                raise self.failures.pop(0)
            return await super().send(hop)
        finally:
            self.in_flight -= 1


@dataclass
class Rig:
    transport: ReplayTransport
    clock: FakeClock
    crawl: CrawlConfig
    site: SiteConfig
    polite: PoliteFetcher
    rules: SiteRules
    reader: SitemapReader
    exchanges: list[Exchange] = field(default_factory=list)

    def asked(self) -> list[str]:
        return self.transport.urls_asked()


def rig(
    exchanges: list[Exchange],
    *,
    crawl: Mapping[str, object] | None = None,
    site: Mapping[str, object] | None = None,
    transport: ReplayTransport | None = None,
    ports: tuple[int, ...] = (),
    **fetch_settings: Any,
) -> Rig:
    transport = transport or ReplayTransport(exchanges)
    transport.exchanges = exchanges
    source_id = uuid4()
    if ports:
        fetch_settings["allow"] = [
            {
                "sources": [str(source_id)],
                "host": "site.test",
                "ports": list(ports),
                "networks": ["100.128.0.0/16"],
                "plain_http_credentials": False,
            }
        ]
    fetcher = replay_fetcher(transport, source_id=source_id, **fetch_settings)
    source = make_source(fetcher=fetcher, source_id=source_id)
    clock = FakeClock()
    crawl_cfg = crawl_config(**(crawl or {}))
    site_cfg = parse_site_config({"min_delay_seconds": 0, **(site or {})}, crawl_cfg)
    polite = PoliteFetcher(
        source,
        site_cfg,
        crawl_delay=lambda host: rules.crawl_delay(host),
        clock=clock.clock,
        sleep=clock.sleep,
        wall_clock=clock.wall_clock,
    )
    rules = SiteRules(source, crawl_cfg, site_cfg, polite, wall_clock=clock.wall_clock)
    reader = SitemapReader(source, crawl_cfg, site_cfg, rules, polite)
    return Rig(transport, clock, crawl_cfg, site_cfg, polite, rules, reader, exchanges)
