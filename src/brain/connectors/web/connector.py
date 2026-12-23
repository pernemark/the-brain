"""``WebConnector``: the web source type (criteria 2, 5, 9 and 10 of M04-4).

``changes`` runs one pass per epoch in ``batch_pages`` steps (checkpoint ``web1:<epoch>:<pos>``,
``checkpoint_policy``); a fresh instance replays the pass's first steps without reporting them.
``discover`` runs one whole pass and lists what it may (``listing_policy``); after a transient
failure it raises ``CrawlIncomplete``. A ``Discovery`` and every ``ChangeBatch`` are ``partial``
when the pass so far is not complete (``report_calc``; M04-22). ``fetch`` returns a body
``changes`` held or reads the page again. ``permissions`` gives ``public`` only for a URL in
normal form, in the current scope, allowed by robots, whose latest observation on this instance
(by the pass, ``fetch`` or ``permissions``) is an anonymous 2xx answer; a newer request always
replaces an older observation (decision 10). Every other case raises ``PermissionUnknown``,
``ItemGone`` or ``ItemDenied``.

State lives on the instance for one source and its settings: the pass in progress, the site (polite
fetcher and robots rules) of the latest pass or call, the observations of that pass (one per step,
plus at most ``MAX_CALL_OBSERVATIONS`` from calls for URLs the pass did not reach) and the bodies
held from the latest ``changes`` call (at most ``BATCH_BYTES``). The connector sends no credential,
reads no secret and keeps no cookie.

The connector is registered by ``src/brain/worker/connectors.py`` as
``(CONNECTOR_TYPE, factory)``; ``factory`` takes no argument, does no I/O and returns a new
instance per call.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import NoReturn
from uuid import UUID

from brain.connectors.web import (
    checkpoint_policy,
    listing_policy,
    page_policy,
    page_read,
    title_policy,
    url_policy,
)
from brain.connectors.web.connector_config_policy import WebSettings, parse_web_config
from brain.connectors.web.crawl import Pass
from brain.connectors.web.observation_calc import Held, HeldBodies, Observations
from brain.connectors.web.page_policy import CrawlIncomplete, PageOutcome, PageUnavailable
from brain.connectors.web.page_read import Clocks, PageRead, Site
from brain.connectors.web.polite_fetch import HostUnavailable
from brain.connectors.web.site_rules import DISALLOWED
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

CONNECTOR_TYPE = "web"

_Key = tuple[UUID, WebSettings, connector_api.SourceLimits]


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class _Run:
    epoch: int
    crawl: Pass


class WebConnector:
    """The web connector. Built without arguments and without I/O."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], datetime] = _now,
    ) -> None:
        self._clocks = Clocks(clock, sleep, wall_clock)
        self._key: _Key | None = None
        self._run: _Run | None = None
        self._site: Site | None = None
        self._observed = Observations()
        self._held = HeldBodies()

    @property
    def connector_type(self) -> str:
        return CONNECTOR_TYPE

    @property
    def principal_namespaces(self) -> frozenset[str]:
        return frozenset()

    def _context(self, source: connector_api.Source, settings: WebSettings) -> None:
        """Forget everything learnt for another source or other settings."""
        key = (source.id, settings, source.limits)
        if self._key != key:
            self._key = key
            self._reset()

    def _reset(self) -> None:
        self._run = None
        self._site = None
        self._observed = Observations()
        self._held = HeldBodies()

    async def _start(self, source: connector_api.Source, settings: WebSettings) -> Pass:
        self._reset()
        crawl = Pass(
            source,
            settings,
            clock=self._clocks.clock,
            sleep=self._clocks.sleep,
            wall_clock=self._clocks.wall_clock,
        )
        await crawl.start()
        self._site = crawl.site
        return crawl

    async def _step(self, crawl: Pass) -> PageOutcome | None:
        outcome = await crawl.step()
        if outcome is not None:
            self._observed.observe(outcome.url.text, outcome.kind, outcome.observed_at, call=False)
        return outcome

    async def changes(
        self, source: connector_api.Source, checkpoint: connector_api.Checkpoint | None
    ) -> connector_api.ChangeBatch:
        settings = parse_web_config(source.config)
        epoch, position = checkpoint_policy.parse_checkpoint(checkpoint)
        self._context(source, settings)
        self._held = HeldBodies()
        run = self._run
        if run is None or run.epoch != epoch or run.crawl.position != position:
            run = _Run(epoch, await self._start(source, settings))
            while run.crawl.position < position:
                if await self._step(run.crawl) is None:
                    return self._finished(epoch, [], run.crawl)
            self._run = run
        changes: list[connector_api.Change] = []
        for _ in range(settings.batch_pages):
            outcome = await self._step(run.crawl)
            if outcome is None:
                return self._finished(epoch, changes, run.crawl)
            change = listing_policy.change_of(outcome, epoch)
            if change is not None:
                changes.append(change)
            self._hold(outcome)
        next_checkpoint = checkpoint_policy.checkpoint_of(epoch, run.crawl.position)
        partial = not run.crawl.report().complete
        return connector_api.ChangeBatch(changes, next_checkpoint, False, partial=partial)

    def _finished(
        self, epoch: int, changes: list[connector_api.Change], crawl: Pass
    ) -> connector_api.ChangeBatch:
        self._run = None
        following = checkpoint_policy.checkpoint_of(epoch + 1, 0)
        partial = not crawl.report().complete
        return connector_api.ChangeBatch(changes, following, True, partial=partial)

    def _hold(self, outcome: PageOutcome) -> None:
        content = outcome.content
        if outcome.kind == "item" and content is not None and outcome.revision is not None:
            held = Held(
                outcome.revision, content, outcome.media_type, outcome.title, outcome.observed_at
            )
            self._held.hold(outcome.url.text, held)

    async def discover(self, source: connector_api.Source) -> connector_api.Discovery:
        settings = parse_web_config(source.config)
        self._context(source, settings)
        crawl = await self._start(source, settings)
        items: list[connector_api.DiscoveredItem] = []
        while (outcome := await self._step(crawl)) is not None:
            listed = listing_policy.listing_of(outcome)
            if listed is not None:
                items.append(listed)
        report = crawl.report()
        if report.transient:
            raise CrawlIncomplete
        for url, reason in crawl.uncrawled():
            if url.text not in self._observed:
                items.append(listing_policy.uncrawled(url, reason))
        collections: dict[str, connector_api.DiscoveredCollection] = {}
        for item in items:
            if item.collection_id is not None and item.collection_id not in collections:
                origin = item.collection_id
                collections[origin] = connector_api.DiscoveredCollection(origin, origin)
        listed_collections = list(collections.values())
        return connector_api.Discovery(listed_collections, items, partial=not report.complete)

    def _url(self, item_ref: connector_api.ItemRef, settings: WebSettings) -> WebUrl | None:
        """The URL of ``item_ref`` when its id is a URL in normal form within the scope."""
        if type(item_ref) is not connector_api.ItemRef:
            raise connector_api.InvalidValue("item_ref must be an ItemRef")
        external_id = item_ref.external_id
        url = url_policy.normalise(external_id, query=settings.crawl.query)
        if type(url) is not WebUrl or url.text != external_id:
            return None
        return url if settings.crawl.scope.check(url) is None else None

    async def _robots(
        self, source: connector_api.Source, settings: WebSettings, url: WebUrl
    ) -> tuple[Site, str | None]:
        if self._site is None:
            self._site = page_read.open_site(source, settings, self._clocks)
        site = self._site
        await site.rules.load(url)
        return site, site.rules.check(url)

    async def _read(
        self, source: connector_api.Source, settings: WebSettings, site: Site, url: WebUrl
    ) -> PageRead:
        read = await page_read.read_page(
            site, settings, url, source.limits.max_item_bytes, self._clocks
        )
        self._observed.observe(url.text, read.kind, read.observed_at, call=True)
        return read

    async def fetch(
        self, source: connector_api.Source, item_ref: connector_api.ItemRef
    ) -> connector_api.FetchedItem:
        settings = parse_web_config(source.config)
        self._context(source, settings)
        url = self._url(item_ref, settings)
        if url is None:
            raise connector_api.ItemGone("the page is not part of this source")
        site, verdict = await self._robots(source, settings, url)
        if verdict == DISALLOWED:
            raise connector_api.ItemGone("the page is not part of this source")
        if verdict is not None:
            raise PageUnavailable
        held = self._held.take(url.text, item_ref.source_revision)
        if held is not None:
            return listing_policy.fetched_item(
                url, held.content, held.media_type, held.title, held.observed_at
            )
        read = await self._read(source, settings, site, url)
        response = read.response
        if read.kind == "item" and response is not None:
            title = None if read.facts is None else _clean(read.facts.title)
            return listing_policy.fetched_item(
                url, response.content, response.media_type, title, read.observed_at
            )
        _raise_for(read.kind, fetching=True)

    async def permissions(
        self, source: connector_api.Source, item_ref: connector_api.ItemRef
    ) -> connector_api.PermissionEvidence:
        settings = parse_web_config(source.config)
        self._context(source, settings)
        url = self._url(item_ref, settings)
        if url is None:
            raise connector_api.PermissionUnknown("the page's permission evidence is unknown")
        site, verdict = await self._robots(source, settings, url)
        if verdict is not None:
            raise connector_api.PermissionUnknown("the page's permission evidence is unknown")
        observed = self._observed.get(url.text)
        if observed is None:
            read = await self._read(source, settings, site, url)
            observed = (read.kind, read.observed_at)
        kind, observed_at = observed
        if kind in page_policy.READABLE:
            return connector_api.PermissionEvidence(frozenset({connector_api.PUBLIC}), observed_at)
        _raise_for(kind, fetching=False)


def factory() -> WebConnector:
    """A new connector for the worker's registry: no argument, no I/O."""
    return WebConnector()


def _clean(title: str | None) -> str | None:
    return None if title is None else title_policy.clean_title(title)


def _raise_for(kind: str, *, fetching: bool) -> NoReturn:
    """The error of an outcome that gives neither content nor evidence."""
    if kind in page_policy.GONE:
        raise connector_api.ItemGone("the page is gone")
    if kind == "denied":
        raise connector_api.ItemDenied("the page is denied to anonymous readers")
    if not fetching:
        raise connector_api.PermissionUnknown("the page's permission evidence is unknown")
    if kind == "too_large":
        raise connector_api.ItemTooLarge("the page is larger than the item size limit")
    if kind == "unavailable":
        raise HostUnavailable
    raise PageUnavailable
