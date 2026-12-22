"""The per-pass memory budget of the web connector (pure; decision 9 of M04-4).

Every URL a pass holds (admitted, redirect alias, buffered sitemap entry, or retained for listing
as uncrawled) is charged ``URL_TEXT_FACTOR * len(text) + URL_OVERHEAD_BYTES`` against
``PASS_URL_BYTES`` (amendment of 2026-12-21, from the criterion 13 measurement). The factor
covers the copies of the URL's text and of its parts the pass keeps; the overhead covers the rest
(the ``WebUrl``, the frontier's entries, the ``ContentIndex`` digest, the connector's observation
and one ``DiscoveredItem``).

Of ``PASS_URL_BYTES``, ``LISTING_RESERVE_BYTES`` is kept for the URLs retained for listing (at most
``MAX_LISTED_UNCRAWLED``), so that a URL refused for the budget can still be listed ``skipped`` and
keep its stored copy (decision 7). An offer is refused ``url_budget`` when its charge would take
the URLs held for crawling past ``CRAWL_URL_BYTES``; the total never passes ``PASS_URL_BYTES``.

The other bounds of a pass: ``BATCH_BYTES`` of bodies held between ``changes`` and ``fetch``, and
(``html_policy``) ``MAX_HTML_BYTES`` of HTML parsed per page with ``MAX_LINKS_PER_PAGE`` links.
"""

from __future__ import annotations

from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api

PASS_URL_BYTES = 48 * 1024 * 1024
URL_TEXT_FACTOR = 6
URL_OVERHEAD_BYTES = 1792
BATCH_BYTES = 16 * 1024 * 1024
MAX_LISTED_UNCRAWLED = 1000
LISTING_RESERVE_BYTES = 4 * 1024 * 1024
CRAWL_URL_BYTES = PASS_URL_BYTES - LISTING_RESERVE_BYTES


def charge(url: WebUrl) -> int:
    """What holding ``url`` costs the pass."""
    if type(url) is not WebUrl:
        raise connector_api.InvalidValue("url must be a WebUrl")
    return URL_TEXT_FACTOR * len(url.text) + URL_OVERHEAD_BYTES


class UrlBudget:
    """The bytes charged for the URLs one pass holds."""

    def __init__(self) -> None:
        self.crawl = 0
        self.listing = 0
        self.listed = 0

    def fits(self, cost: int) -> bool:
        """Whether a URL of ``cost`` may be held for crawling."""
        return self.crawl + cost <= CRAWL_URL_BYTES

    def take(self, cost: int) -> bool:
        """Charge ``cost`` for crawling; ``False`` (and nothing charged) when it does not fit."""
        if not self.fits(cost):
            return False
        self.crawl += cost
        return True

    def give_back(self, cost: int) -> None:
        """Release ``cost`` charged by ``take`` (a buffered sitemap entry the frontier refused)."""
        if not 0 <= cost <= self.crawl:
            raise connector_api.InvalidValue("more was given back than was taken")
        self.crawl -= cost

    def take_listing(self, cost: int) -> bool:
        """Charge ``cost`` for a URL retained for listing, at most ``MAX_LISTED_UNCRAWLED``."""
        if self.listed >= MAX_LISTED_UNCRAWLED or self.listing + cost > LISTING_RESERVE_BYTES:
            return False
        self.listing += cost
        self.listed += 1
        return True

    @property
    def total(self) -> int:
        return self.crawl + self.listing
