"""What ``WebConnector.discover`` lists: one whole pass (criterion 9 of M04-4).

``discover(crawl, observed)`` takes the steps of a started pass, records each outcome and lists what
it may (``listing_policy``), then the URLs a budget cut kept from the pass (decision 7). After a
transient failure it raises ``CrawlIncomplete``. A ``Discovery`` is ``partial`` when the pass was
not complete (``report_calc``; M04-22); then the known pages that the pass did not reach are asked
too (``known_pages``; M12-53). It is ``partial`` as well when the source is full and a new page was
left out (``room``; M12-68), but that says nothing about the pages the source holds: no known page
is asked for it, and one that a complete pass did not find is gone. ``step`` is one step of a pass,
for ``changes`` too, and ``over`` is what is said once at the end of a pass.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from datetime import datetime

from brain.connectors.web import listing_policy
from brain.connectors.web.crawl import Pass
from brain.connectors.web.known_pages import KnownPages
from brain.connectors.web.observation_calc import Observations
from brain.connectors.web.page_policy import READABLE, CrawlIncomplete, PageOutcome
from brain.core import connector_api

logger = logging.getLogger(__name__)


async def step(crawl: Pass, observed: Observations) -> PageOutcome | None:
    """The next step of the pass, its outcome recorded; ``None`` when the pass is over."""
    outcome = await crawl.step()
    if outcome is not None:
        observed.observe(outcome.url.text, outcome.kind, outcome.observed_at, call=False)
    return outcome


def over(source: connector_api.Source, crawl: Pass) -> None:
    """The pass, with what followed it, is over. One warning when a robots.txt was past the bound
    (``site_rules``): that lasts, and the site answers it with 200, so the operator is told. It
    names the source and the number of origins, no address. One in the same way when the source is
    full (``room``), with the number of new pages that were left out."""
    said = {
        "web robots rules over the bound": crawl.site.rules.over_bound,
        "web source is full": crawl.room.left_out,
    }
    for message, count in said.items():
        if count:
            fields = {"source_id": str(source.id), "count": count}
            logger.warning(message, extra={"fields": fields})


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
    readable: dict[str, deque[str]] = {}
    while (outcome := await step(crawl, observed)) is not None:
        listed = listing_policy.listing_of(outcome)
        if listed is not None:
            listing[outcome.url.text] = listed
        if outcome.kind in READABLE:
            readable.setdefault(outcome.url.host, deque()).append(outcome.url.text)
    report = crawl.report()
    if report.transient:
        over(source, crawl)
        raise CrawlIncomplete
    uncrawled: dict[str, connector_api.DiscoveredItem] = {}
    for url, reason in crawl.uncrawled():
        await crawl.turns.give()
        if url.text not in observed:
            uncrawled[url.text] = listing_policy.uncrawled(url, reason)
    if not report.complete:
        known = KnownPages(
            source, crawl, observed, listing, readable, shuffle=shuffle, wall_clock=wall_clock
        )
        await known.run(uncrawled)
    over(source, crawl)
    items = [*listing.values(), *uncrawled.values()]
    origins = dict.fromkeys(item.collection_id for item in items if item.collection_id is not None)
    collections = [connector_api.DiscoveredCollection(origin, origin) for origin in origins]
    return connector_api.Discovery(collections, items, partial=crawl.partial)
