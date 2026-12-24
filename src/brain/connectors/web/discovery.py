"""What ``WebConnector.discover`` lists: one whole pass (criterion 9 of M04-4).

``discover(crawl, observed)`` takes the steps of a started pass, records each outcome and lists what
it may (``listing_policy``), then the URLs a budget cut kept from the pass (decision 7). After a
transient failure it raises ``CrawlIncomplete``. A ``Discovery`` is ``partial`` when the pass was
not complete (``report_calc``; M04-22). ``step`` is one step of a pass, for ``changes`` too.
"""

from __future__ import annotations

from brain.connectors.web import listing_policy
from brain.connectors.web.crawl import Pass
from brain.connectors.web.observation_calc import Observations
from brain.connectors.web.page_policy import CrawlIncomplete, PageOutcome
from brain.core import connector_api


async def step(crawl: Pass, observed: Observations) -> PageOutcome | None:
    """The next step of the pass, its outcome recorded; ``None`` when the pass is over."""
    outcome = await crawl.step()
    if outcome is not None:
        observed.observe(outcome.url.text, outcome.kind, outcome.observed_at, call=False)
    return outcome


async def discover(crawl: Pass, observed: Observations) -> connector_api.Discovery:
    """Every step of a started pass, listed (see the module docstring)."""
    items: list[connector_api.DiscoveredItem] = []
    while (outcome := await step(crawl, observed)) is not None:
        listed = listing_policy.listing_of(outcome)
        if listed is not None:
            items.append(listed)
    report = crawl.report()
    if report.transient:
        raise CrawlIncomplete
    for url, reason in crawl.uncrawled():
        if url.text not in observed:
            items.append(listing_policy.uncrawled(url, reason))
    collections: dict[str, connector_api.DiscoveredCollection] = {}
    for item in items:
        if item.collection_id is not None and item.collection_id not in collections:
            origin = item.collection_id
            collections[origin] = connector_api.DiscoveredCollection(origin, origin)
    listed_collections = list(collections.values())
    return connector_api.Discovery(listed_collections, items, partial=not report.complete)
