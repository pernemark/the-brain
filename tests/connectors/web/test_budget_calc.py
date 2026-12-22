"""Decision 9 and criterion 13 of M04-4 (as amended 2026-12-21): the per-pass URL budget, pure.

The URLs are synthetic, under ``.test``.
"""

from __future__ import annotations

import pytest

from brain.connectors.web import html_policy, sitemaps
from brain.connectors.web.budget_calc import (
    BATCH_BYTES,
    CRAWL_URL_BYTES,
    LISTING_RESERVE_BYTES,
    MAX_LISTED_UNCRAWLED,
    PASS_URL_BYTES,
    URL_OVERHEAD_BYTES,
    URL_TEXT_FACTOR,
    UrlBudget,
    charge,
)
from brain.connectors.web.url_policy import MAX_URL_LENGTH, WebUrl, normalise
from brain.core import connector_api

MIB = 1024 * 1024


def url_of_length(length: int, n: int = 0) -> WebUrl:
    head = f"https://site.test/{n:06d}/"
    url = normalise(head + "a" * (length - len(head)))
    assert isinstance(url, WebUrl)
    assert len(url.text) == length
    return url


def test_the_constants() -> None:
    assert PASS_URL_BYTES == 48 * MIB
    assert URL_TEXT_FACTOR == 6
    assert URL_OVERHEAD_BYTES == 1792
    assert LISTING_RESERVE_BYTES == 4 * MIB
    assert CRAWL_URL_BYTES == PASS_URL_BYTES - LISTING_RESERVE_BYTES == 44 * MIB
    assert BATCH_BYTES == 16 * MIB
    assert MAX_LISTED_UNCRAWLED == 1000
    assert html_policy.MAX_HTML_BYTES == 4 * MIB
    assert html_policy.MAX_LINKS_PER_PAGE == 5000
    assert html_policy.MAX_TAG_CHARS == 16 * 1024
    assert sitemaps.MAX_SITEMAP_BYTES == 16 * MIB


@pytest.mark.parametrize(("length", "expected"), [(30, 1972), (80, 2272), (2048, 14080)])
def test_the_charge(length: int, expected: int) -> None:
    assert charge(url_of_length(length)) == expected


def test_the_charge_needs_a_web_url() -> None:
    with pytest.raises(connector_api.InvalidValue):
        charge("https://site.test/")  # type: ignore[arg-type]


def fill(length: int) -> int:
    """How many distinct URLs of ``length`` characters the crawl part of the budget takes."""
    budget = UrlBudget()
    taken = 0
    while budget.take(charge(url_of_length(length, taken))):
        taken += 1
    assert budget.crawl <= CRAWL_URL_BYTES
    assert not budget.fits(charge(url_of_length(length)))
    return taken


@pytest.mark.parametrize(("length", "capacity"), [(30, 23396), (80, 20306), (2048, 3276)])
def test_the_capacity_per_pass(length: int, capacity: int) -> None:
    """A charge of one byte less per URL would admit more URLs at the bound."""
    assert fill(length) == capacity == CRAWL_URL_BYTES // charge(url_of_length(length))


def test_take_at_the_bound_and_one_byte_past() -> None:
    budget = UrlBudget()
    assert budget.take(CRAWL_URL_BYTES - 10)
    assert not budget.take(11)
    assert budget.crawl == CRAWL_URL_BYTES - 10
    assert budget.take(10)
    assert budget.crawl == CRAWL_URL_BYTES
    assert not budget.fits(1)
    assert budget.total == CRAWL_URL_BYTES


def test_give_back() -> None:
    budget = UrlBudget()
    assert budget.take(100)
    budget.give_back(40)
    assert budget.crawl == 60
    with pytest.raises(connector_api.InvalidValue):
        budget.give_back(61)
    with pytest.raises(connector_api.InvalidValue):
        budget.give_back(-1)
    budget.give_back(60)
    assert budget.crawl == 0


def test_the_listing_reserve_at_its_bound_and_one_byte_past() -> None:
    budget = UrlBudget()
    assert budget.take_listing(LISTING_RESERVE_BYTES - 5)
    assert not budget.take_listing(6)
    assert budget.take_listing(5)
    assert budget.listing == LISTING_RESERVE_BYTES
    assert not budget.take_listing(1)
    assert budget.listed == 2


def test_at_most_max_listed_uncrawled_are_kept_for_listing() -> None:
    budget = UrlBudget()
    for _ in range(MAX_LISTED_UNCRAWLED):
        assert budget.take_listing(1)
    assert not budget.take_listing(1)
    assert budget.listed == MAX_LISTED_UNCRAWLED


def test_the_reserve_holds_the_listing_of_short_urls() -> None:
    """All 1000 listed URLs fit the reserve up to about 1800 bytes of charge (amendment 3)."""
    budget = UrlBudget()
    for n in range(MAX_LISTED_UNCRAWLED):
        assert budget.take_listing(charge(url_of_length(80, n)))
    assert LISTING_RESERVE_BYTES // charge(url_of_length(MAX_URL_LENGTH)) == 297


def test_the_listing_does_not_touch_the_crawl_part() -> None:
    budget = UrlBudget()
    assert budget.take(CRAWL_URL_BYTES)
    assert budget.take_listing(LISTING_RESERVE_BYTES)
    assert budget.total == PASS_URL_BYTES
