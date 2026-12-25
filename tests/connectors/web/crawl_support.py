"""Helpers of the M04-4 tests: a synthetic web site served by a replay transport.

Every host is under ``.test`` (RFC 6761) and every page is synthetic, built here. ``SiteTransport``
serves a mutable mapping of URL to response any number of times (a site that changes between
passes), records every request, and opens no socket; the fetch layer's real policy, redirects and
limits run above it. ``Web`` builds the source and connectors with a fake clock, so no test waits.
Its view of the known items answers and is empty (``View``) until a test adds to it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from brain.connectors.web.connector import WebConnector
from brain.connectors.web.connector_config_policy import WebSettings, parse_web_config
from brain.connectors.web.crawl import Pass
from brain.core import connector_api
from brain.core.fetch_adapters import Hop, check_hop
from brain.core.fetch_values import authorization
from brain.core.secret_refs import no_secrets
from brain.testing.fake_fetch import (
    FAKE_PUBLIC_ADDRESS,
    Answer,
    Replayed,
    ReplayTransport,
    SentHop,
    UnexpectedRequest,
    replay_fetcher,
)

from .site_support import FakeClock

SITE = "https://site.test"
SHUT = "https://shut.test"  # its robots.txt can be read, and then its address is refused
HOSTS = ("site.test", "other.test", "third.test", "far.test")
Pairs = tuple[tuple[str, str], ...]
HTML = "text/html; charset=utf-8"


def _shut(earlier: int) -> tuple[str, ...]:
    return ("10.0.0.5",) if earlier else (FAKE_PUBLIC_ADDRESS,)


@dataclass(frozen=True)
class Page:
    status: int = 200
    headers: Pairs = ()
    body: bytes = b""


def html(*links: str, title: str | None = None, head: str = "", body: str = "") -> Page:
    """A synthetic HTML page linking to ``links`` in order."""
    anchors = "".join(f'<a href="{link}">l</a>' for link in links)
    named = "" if title is None else f"<title>{title}</title>"
    text = f"<html><head>{named}{head}</head><body>{body}{anchors}</body></html>"
    return Page(200, (("Content-Type", HTML),), text.encode("utf-8"))


def text(body: str | bytes, status: int = 200, content_type: str = "text/plain") -> Page:
    data = body.encode("utf-8") if isinstance(body, str) else body
    return Page(status, (("Content-Type", content_type),), data)


def status(code: int, headers: Pairs = (), body: bytes = b"") -> Page:
    return Page(code, headers, body)


def redirect(location: str, code: int = 301) -> Page:
    return Page(code, (("Location", location),), b"")


ROBOTS_OPEN = text("User-agent: *\nAllow: /\n")


@dataclass
class SiteTransport(ReplayTransport):
    """Serves ``pages`` (normal-form URL text to ``Page``) any number of times."""

    pages: dict[str, Page] = field(default_factory=dict)
    clock: FakeClock | None = None
    timeline: list[tuple[str, float, int]] = field(default_factory=list)

    async def send(self, hop: Hop) -> Replayed:
        self.asked.append(hop)
        check_hop(hop)
        headers = list(hop.headers)
        if hop.credential is not None:
            headers.append(("Authorization", authorization(hop.credential)))
        url = hop.url.text
        self.sent.append(SentHop(hop.method, url, hop.addresses[0], tuple(headers), hop.body))
        page = self.pages.get(url)
        if page is None:
            self.unexpected.append(url)
            raise UnexpectedRequest("no page for this request")
        replayed = Replayed(page.status, page.headers, page.body)
        self.responses.append(replayed)
        if self.clock is not None:
            self.timeline.append((url, self.clock.now, page.status))
        return replayed


@dataclass
class View:
    """The known items of a source, as the engine's view gives them (M04-15): live ones, by id.
    ``cut_after`` makes the read after that many pages fail; ``reads`` counts the reads, and
    ``lookups`` holds the ids of each look-up: an ordinary source makes none (M12-68)."""

    items: dict[str, connector_api.KnownItem] = field(default_factory=dict)
    cut_after: int | None = None
    reads: int = 0
    lookups: list[tuple[str, ...]] = field(default_factory=list)

    def add(self, *ids: str, hidden: bool = False, revision: str | None = "sha256:old") -> None:
        digest = None if hidden else connector_api.evidence_digest({connector_api.PUBLIC})
        for one in ids:
            self.items[one] = connector_api.KnownItem(one, "p", False, revision, "k", digest)

    def delete(self, one: str) -> None:
        self.items[one] = connector_api.KnownItem(one, "p", True, "sha256:old", "k", None)

    async def lookup(self, external_ids: tuple[str, ...]) -> dict[str, connector_api.KnownItem]:
        self.lookups.append(external_ids)
        return {one: self.items[one] for one in external_ids if one in self.items}

    async def live_after(
        self, after: str | None, limit: int
    ) -> tuple[connector_api.KnownItem, ...]:
        self.reads += 1
        if self.cut_after is not None and self.reads > self.cut_after:
            raise connector_api.KnownItemsUnavailable
        live = (one for one, item in self.items.items() if not item.deleted)
        ids = sorted(one for one in live if after is None or one > after)
        return tuple(self.items[one] for one in ids[:limit])


@dataclass
class Web:
    transport: SiteTransport
    clock: FakeClock
    source: connector_api.Source
    view: View = field(default_factory=View)

    def connector(self) -> WebConnector:
        return WebConnector(
            clock=self.clock.clock, sleep=self.clock.sleep, wall_clock=self.clock.wall_clock
        )

    def settings(self) -> WebSettings:
        return parse_web_config(self.source.config)

    def crawl(self) -> Pass:
        return Pass(
            self.source,
            self.settings(),
            clock=self.clock.clock,
            sleep=self.clock.sleep,
            wall_clock=self.clock.wall_clock,
        )

    def asked(self) -> list[str]:
        return self.transport.urls_asked()

    def reset_requests(self) -> None:
        self.transport.asked.clear()
        self.transport.sent.clear()


def settings_with(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The settings of a source over ``SITE``, with ``config`` over them."""
    settings: dict[str, Any] = {
        "seeds": [{"url": f"{SITE}/"}],
        "include": [{"host": "site.test"}],
        "min_delay_seconds": 0,
    }
    return settings | dict(config or {})


def web(
    pages: Mapping[str, Page],
    config: Mapping[str, Any] | None = None,
    *,
    max_item_bytes: int = connector_api.SourceLimits().max_item_bytes,
    source_id: UUID | None = None,
    robots: bool = True,
    answers: Mapping[str, Answer] | None = None,
    transport_type: type[SiteTransport] = SiteTransport,
    **fetch_settings: Any,
) -> Web:
    """A source over ``pages``; ``robots`` adds an open robots.txt for every origin not given."""
    served = dict(pages)
    if robots:
        origins = {url.split("/", 3)[0] + "//" + url.split("/", 3)[2] for url in served}
        for origin in origins:
            served.setdefault(f"{origin}/robots.txt", ROBOTS_OPEN)
    transport = transport_type([], pages=served)
    source_id = source_id or uuid4()
    resolved: dict[str, Answer] = dict.fromkeys(HOSTS, (FAKE_PUBLIC_ADDRESS,))
    resolved |= {"shut.test": _shut} | dict(answers or {})
    fetcher = replay_fetcher(transport, source_id=source_id, answers=resolved, **fetch_settings)
    view = View()
    source = connector_api.Source(
        source_id,
        "web",
        settings_with(config),
        no_secrets(),
        limits=connector_api.SourceLimits(max_item_bytes),
        fetcher=fetcher,
        known=connector_api.KnownItems(source_id, view),
    )
    clock = FakeClock()
    transport.clock = clock
    return Web(transport, clock, source, view)


def spacing_ok(w: Web, seconds: float) -> bool:
    """Whether every request to a host, other than a redirect hop of the same fetch, came at
    least ``seconds`` after the previous one on the fake clock (the request right after a host's
    robots.txt included)."""
    last: dict[str, tuple[str, float, int]] = {}
    for url, at, code in w.transport.timeline:
        host = url.split("/", 3)[2]
        if host in last:
            _, previous, previous_code = last[host]
            redirect_hop = 300 <= previous_code < 400
            if not redirect_hop and at - previous < seconds - 1e-9:
                return False
        last[host] = (url, at, code)
    return True


async def drain(
    connector: WebConnector,
    source: connector_api.Source,
    start: str | None = None,
) -> tuple[list[connector_api.ChangeBatch], connector_api.Checkpoint]:
    """Every batch of one pass from ``start`` and the checkpoint after it."""
    checkpoint = None if start is None else connector_api.Checkpoint(start)
    batches = []
    while True:
        batch = await connector.changes(source, checkpoint)
        batches.append(batch)
        checkpoint = batch.next_checkpoint
        if batch.complete:
            return batches, checkpoint
