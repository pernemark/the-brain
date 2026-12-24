"""What ``WebConnector.discover`` lists: one whole pass (criterion 9 of M04-4).

``discover(crawl, observed)`` takes the steps of a started pass, records each outcome and lists what
it may (``listing_policy``), then the URLs a budget cut kept from the pass (decision 7). After a
transient failure it raises ``CrawlIncomplete``. A ``Discovery`` is ``partial`` when the pass was
not complete (``report_calc``; M04-22); then the known pages that the pass did not reach are asked
too (``known_pages``; M12-53). ``step`` is one step of a pass, for ``changes`` too.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import datetime

from brain.connectors.web import listing_policy
from brain.connectors.web.crawl import Pass
from brain.connectors.web.known_pages import KnownPages
from brain.connectors.web.observation_calc import Observations
from brain.connectors.web.page_policy import READABLE, CrawlIncomplete, PageOutcome
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api


async def step(crawl: Pass, observed: Observations) -> PageOutcome | None:
    """The next step of the pass, its outcome recorded; ``None`` when the pass is over."""
    outcome = await crawl.step()
    if outcome is not None:
        observed.observe(outcome.url.text, outcome.kind, outcome.observed_at, call=False)
    return outcome


async def discover(
    source: connector_api.Source,
    crawl: Pass,
    observed: Observations,
    *,
    shuffle: Callable[[list[str]], None],
    wall_clock: Callable[[], datetime],
) -> connector_api.Discovery:
    """Every step of a started pass, listed (see the module docstring)."""
    listing: dict[str, connector_api.DiscoveredItem] = {}
    readable: dict[str, deque[WebUrl]] = {}
    while (outcome := await step(crawl, observed)) is not None:
        listed = listing_policy.listing_of(outcome)
        if listed is not None:
            listing[outcome.url.text] = listed
        if outcome.kind in READABLE:
            readable.setdefault(outcome.url.host, deque()).append(outcome.url)
    report = crawl.report()
    if report.transient:
        raise CrawlIncomplete
    uncrawled = {
        url.text: listing_policy.uncrawled(url, reason)
        for url, reason in crawl.uncrawled()
        if url.text not in observed
    }
    if not report.complete:
        known = KnownPages(
            source, crawl, observed, listing, readable, shuffle=shuffle, wall_clock=wall_clock
        )
        await known.run(uncrawled)
    items = [*listing.values(), *uncrawled.values()]
    origins = dict.fromkeys(item.collection_id for item in items if item.collection_id is not None)
    collections = [connector_api.DiscoveredCollection(origin, origin) for origin in origins]
    return connector_api.Discovery(collections, items, partial=not report.complete)
