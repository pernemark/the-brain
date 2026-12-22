"""Criteria 4, 9 and 13 of M04-4: the URL budget and the robots budget inside a pass.

The budgets are lowered for the test by patching the module constants the pass reads, so a
handful of synthetic pages (under ``.test``) reach each bound exactly and one byte past it.
"""

from __future__ import annotations

import pytest

from brain.connectors.web import budget_calc, site_rules
from brain.connectors.web.budget_calc import charge
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api

from .crawl_support import ROBOTS_OPEN, SITE, Web, html, text, web

pytestmark = pytest.mark.anyio

LINKS = [f"/p{n:03d}" for n in range(10)]


def url(raw: str) -> WebUrl:
    parsed = normalise(raw)
    assert isinstance(parsed, WebUrl)
    return parsed


def site() -> Web:
    pages = {f"{SITE}/": html(*LINKS, title="Home")}
    pages |= {SITE + link: html(title=link) for link in LINKS}
    return web(pages, {"max_pages": 1000})


def room_for(pages: int) -> int:
    """The crawl budget that holds the seed and exactly ``pages`` linked pages."""
    return charge(url(f"{SITE}/")) + pages * charge(url(f"{SITE}{LINKS[0]}"))


def listed(discovery: connector_api.Discovery) -> list[tuple[str, str, str | None]]:
    return [
        (i.ref.external_id, i.status, i.reason) for i in discovery.items if i.status == "skipped"
    ]


@pytest.mark.parametrize("extra", [0, -1])
async def test_the_url_budget_at_its_bound_and_one_byte_less(
    monkeypatch: pytest.MonkeyPatch, extra: int
) -> None:
    monkeypatch.setattr(budget_calc, "CRAWL_URL_BYTES", room_for(6) + extra)
    w = site()
    crawl = w.crawl()
    await crawl.start()
    while await crawl.step() is not None:
        pass
    admitted = 6 if extra == 0 else 5
    assert crawl.report().counts["url_budget"] == 10 - admitted
    assert not crawl.report().complete
    assert [u.text for u, _ in crawl.uncrawled()] == [SITE + link for link in LINKS[admitted:]]
    assert {reason for _, reason in crawl.uncrawled()} == {"url_budget"}
    crawled = [u for u in w.asked() if u.startswith(f"{SITE}/p")]
    assert crawled == [SITE + link for link in LINKS[:admitted]]


async def test_discover_lists_url_budget_cuts_without_a_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(budget_calc, "CRAWL_URL_BYTES", room_for(4))
    w = site()
    discovery = await w.connector().discover(w.source)
    assert listed(discovery) == [(SITE + link, "skipped", "url_budget") for link in LINKS[4:]]
    assert all(i.ref.source_revision is None for i in discovery.items if i.status == "skipped")
    available = [i.ref.external_id for i in discovery.items if i.status == "available"]
    assert available == [f"{SITE}/", *(SITE + link for link in LINKS[:4])]


@pytest.mark.parametrize("extra", [0, -1])
async def test_the_listing_reserve_at_its_bound(
    monkeypatch: pytest.MonkeyPatch, extra: int
) -> None:
    monkeypatch.setattr(budget_calc, "CRAWL_URL_BYTES", room_for(0))
    monkeypatch.setattr(
        budget_calc, "LISTING_RESERVE_BYTES", 3 * charge(url(f"{SITE}{LINKS[0]}")) + extra
    )
    w = site()
    discovery = await w.connector().discover(w.source)
    kept = 3 if extra == 0 else 2
    assert listed(discovery) == [(SITE + link, "skipped", "url_budget") for link in LINKS[:kept]]


async def test_charging_text_only_would_admit_more(monkeypatch: pytest.MonkeyPatch) -> None:
    """The budget holds what a short URL costs, not its length: with the room of two pages,
    a charge of the text alone would admit all ten."""
    monkeypatch.setattr(budget_calc, "CRAWL_URL_BYTES", room_for(2))
    w = site()
    crawl = w.crawl()
    await crawl.start()
    while await crawl.step() is not None:
        pass
    assert crawl.report().counts["url_budget"] == 8


async def test_a_sitemap_entry_past_the_budget_stops_the_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entries = "".join(f"<url><loc>{SITE}{link}</loc></url>" for link in LINKS)
    sitemap = f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'
    pages = {
        f"{SITE}/": html(title="Home"),
        f"{SITE}/robots.txt": text(f"User-agent: *\nAllow: /\nSitemap: {SITE}/s.xml\n"),
        f"{SITE}/s.xml": text(sitemap, content_type="application/xml"),
    }
    pages |= {SITE + link: html(title=link) for link in LINKS}
    w = web(pages, {"max_pages": 1000})
    monkeypatch.setattr(budget_calc, "CRAWL_URL_BYTES", room_for(3))
    crawl = w.crawl()
    await crawl.start()
    while await crawl.step() is not None:
        pass
    report = crawl.report()
    assert dict(report.counts) == {"url_budget": 1}  # the reader stopped at the first cut
    assert not report.complete
    assert [u.text for u, _ in crawl.uncrawled()] == [f"{SITE}{LINKS[3]}"]


async def test_discover_lists_an_origin_limit_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(site_rules, "ROBOTS_PASS_BYTES", len(ROBOTS_OPEN.body))
    other = "https://other.test"
    pages = {
        f"{SITE}/": html(f"{other}/x", title="Home"),
        f"{other}/x": html(title="X"),
    }
    w = web(pages, {"include": [{"host": "site.test"}, {"host": "other.test"}]})
    discovery = await w.connector().discover(w.source)
    assert listed(discovery) == [(f"{other}/x", "skipped", "origin_limit")]
    assert f"{other}/x" not in w.asked()
