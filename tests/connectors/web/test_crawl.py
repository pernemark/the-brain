"""Criterion 4 of M04-4: the crawl pass (``crawl.Pass``) on a synthetic site.

Every host is under ``.test`` and every page is synthetic (``crawl_support``). The replay fetcher
runs the real fetch layer, ``PoliteFetcher``, ``SiteRules``, ``SitemapReader`` and ``Frontier``;
the fake clock's ``sleep`` records every politeness wait, so no test waits.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.web import crawl as crawl_module
from brain.connectors.web import page_read as page_read_module
from brain.connectors.web.crawl import Pass
from brain.connectors.web.html_policy import MAX_TAG_CHARS
from brain.connectors.web.page_policy import PageOutcome
from brain.core import connector_api

from .crawl_support import (
    ROBOTS_OPEN,
    SITE,
    Page,
    Web,
    html,
    redirect,
    spacing_ok,
    status,
    text,
    web,
)
from .site_support import urlset

pytestmark = pytest.mark.anyio

OTHER = "https://other.test"
THIRD = "https://third.test"
FAR = "https://far.test"
SCOPE: dict[str, Any] = {
    "include": [{"host": "site.test"}, {"host": "other.test"}, {"host": "third.test"}],
}
ROBOTS = text(f"User-agent: *\nDisallow: /private/\nSitemap: {SITE}/sitemap.xml\n")


def site_pages() -> dict[str, Page]:
    """A synthetic site of 27 pages on three in-scope origins and one out of scope."""
    return {
        f"{SITE}/robots.txt": ROBOTS,
        f"{SITE}/sitemap.xml": text(
            urlset(f"{OTHER}/from-sitemap", f"{SITE}/s1"), content_type="application/xml"
        ),
        f"{SITE}/": html(
            "/a",
            "/b",
            "/private/secret",
            f"{THIRD}/t",
            f"{FAR}/out",
            "/d1/",
            "/d2/",
            "/redir-in",
            "/redir-out",
            "/nofollow",
            "/deep1",
            "mailto:x@site.test",
            title="Home",
        ),
        f"{SITE}/a": html("/a1", "/a2", "/a3", "/b", title="A"),
        f"{SITE}/b": html("/b1", "/b2", title="B"),
        f"{SITE}/a1": html(title="A1"),
        f"{SITE}/a2": html(title="A2"),
        f"{SITE}/a3": html(title="A3"),
        f"{SITE}/b1": html(title="B1"),
        f"{SITE}/b2": html(title="B2"),
        f"{SITE}/s1": html("/s1-child", title="S1"),
        f"{SITE}/s1-child": html(title="S1 child"),
        f"{SITE}/private/secret": html(title="never"),
        f"{SITE}/d1/": html("child", title="Same"),
        f"{SITE}/d2/": html("child", title="Same"),
        f"{SITE}/d1/child": html(title="D1 child"),
        f"{SITE}/d2/child": html(title="never"),
        f"{SITE}/redir-in": redirect(f"{SITE}/target"),
        f"{SITE}/target": html(title="Target"),
        f"{SITE}/redir-out": redirect(f"{FAR}/landing"),
        f"{FAR}/landing": html(title="never kept"),
        f"{SITE}/nofollow": html(
            "/nf-child", title="NF", head='<meta name="robots" content="nofollow">'
        ),
        f"{SITE}/nf-child": html(title="never"),
        f"{SITE}/deep1": html("/deep2", title="Deep 1"),
        f"{SITE}/deep2": html("/deep3", title="Deep 2"),
        f"{SITE}/deep3": html("/deep4", title="Deep 3"),
        f"{SITE}/deep4": html(title="never at depth 3"),
        f"{OTHER}/robots.txt": ROBOTS_OPEN,
        f"{OTHER}/from-sitemap": html(title="Other"),
        f"{THIRD}/robots.txt": ROBOTS_OPEN,
        f"{THIRD}/t": html(title="Third"),
    }


def site(**config: Any) -> Web:
    return web(site_pages(), SCOPE | {"max_depth": 3} | config)


async def run(crawl: Pass) -> list[PageOutcome]:
    await crawl.start()
    outcomes = []
    while (outcome := await crawl.step()) is not None:
        outcomes.append(outcome)
    return outcomes


def summary(outcomes: list[PageOutcome]) -> list[tuple[str, str, int, str | None]]:
    return [(o.url.text, o.kind, o.depth, o.revision) for o in outcomes]


def pages_asked(w: Web) -> list[str]:
    return [url for url in w.asked() if not url.endswith(("/robots.txt", "/sitemap.xml"))]


async def test_the_site_has_at_least_twenty_pages() -> None:
    pages = [url for url in site_pages() if not url.endswith(("/robots.txt", ".xml"))]
    assert len(pages) >= 20


async def test_request_order_robots_sitemaps_then_pages_breadth_first() -> None:
    w = site()
    outcomes = await run(w.crawl())
    asked = w.asked()
    assert asked[:2] == [f"{SITE}/robots.txt", f"{SITE}/sitemap.xml"]
    # the sitemap's second-origin entry is loaded before it is offered, before any page request
    assert asked[2] == f"{OTHER}/robots.txt"
    first_page = asked.index(f"{SITE}/")
    assert first_page == 3
    # breadth first: the seed (depth 0), the sitemap entries (depth 1), then the seed's links
    depths = [o.depth for o in outcomes if o.url.text != f"{SITE}/target"]
    assert depths == sorted(depths)  # a redirect's final URL is queued at the alias's depth
    order = [o.url.text for o in outcomes]
    assert order[:3] == [f"{SITE}/", f"{OTHER}/from-sitemap", f"{SITE}/s1"]
    assert order[3:7] == [f"{SITE}/a", f"{SITE}/b", f"{THIRD}/t", f"{SITE}/d1/"]


async def test_outcomes_of_the_whole_site() -> None:
    w = site()
    crawl = w.crawl()
    outcomes = await run(crawl)
    kinds = {o.url.text: o.kind for o in outcomes}
    assert kinds[f"{SITE}/d1/"] == "item"
    assert kinds[f"{SITE}/d2/"] == "duplicate"
    assert kinds[f"{SITE}/redir-in"] == "redirected"
    assert kinds[f"{SITE}/target"] == "item"
    assert kinds[f"{SITE}/redir-out"] == "redirected"
    assert kinds[f"{SITE}/nofollow"] == "item"
    assert all(kind in ("item", "duplicate", "redirected") for kind in kinds.values())
    assert crawl.position == len(outcomes)
    report = crawl.report()
    assert report.counts["robots_disallowed"] == 1
    assert report.counts["out_of_scope"] >= 1
    assert report.counts["redirected"] == 2
    assert report.counts["redirect_out_of_scope"] == 1
    assert report.counts["duplicate_content"] == 1
    assert report.counts["too_deep"] == 1
    assert report.counts["link_invalid"] == 1
    assert report.transient is False
    assert await crawl.step() is None
    assert crawl.position == len(outcomes)


async def test_a_robots_disallowed_link_is_never_requested() -> None:
    w = site()
    await run(w.crawl())
    assert f"{SITE}/private/secret" not in w.asked()


async def test_a_sitemap_entry_on_a_second_origin_is_loaded_before_its_offer() -> None:
    w = site()
    outcomes = await run(w.crawl())
    asked = w.asked()
    assert asked.index(f"{OTHER}/robots.txt") < asked.index(f"{OTHER}/from-sitemap")
    assert any(o.url.text == f"{OTHER}/from-sitemap" and o.depth == 1 for o in outcomes)


async def test_a_link_to_a_third_origin_is_loaded_before_its_offer() -> None:
    w = site()
    await run(w.crawl())
    asked = w.asked()
    assert asked.index(f"{THIRD}/robots.txt") < asked.index(f"{THIRD}/t")
    assert f"{FAR}/out" not in asked


async def test_the_depth_cut() -> None:
    w = site()
    outcomes = await run(w.crawl())
    seen = {o.url.text: o.depth for o in outcomes}
    assert seen[f"{SITE}/deep3"] == 3
    assert f"{SITE}/deep4" not in seen
    assert f"{SITE}/deep4" not in w.asked()


async def test_the_page_cut() -> None:
    w = site(max_pages=5)
    crawl = w.crawl()
    outcomes = await run(crawl)
    assert len(outcomes) == 5
    assert crawl.report().counts["page_limit"] >= 1
    assert crawl.report().complete is False
    retained = {url.text: reason for url, reason in crawl.uncrawled()}
    assert retained[f"{SITE}/a1"] == "page_limit"
    assert all(reason in crawl_module.LISTED_REASONS for reason in retained.values())


async def test_a_redirect_within_scope_offers_the_final_url() -> None:
    w = site()
    outcomes = await run(w.crawl())
    order = [o.url.text for o in outcomes]
    assert order.index(f"{SITE}/redir-in") < order.index(f"{SITE}/target")
    assert w.asked().count(f"{SITE}/target") == 2  # once followed by the fetch layer, once popped


async def test_a_redirect_out_of_scope_is_not_followed_by_the_crawl() -> None:
    w = site()
    outcomes = await run(w.crawl())
    assert all(not o.url.text.startswith(FAR) for o in outcomes)
    assert w.asked().count(f"{FAR}/landing") == 1  # the fetch layer's own hop only


async def test_a_nofollow_page_has_its_links_ignored() -> None:
    w = site()
    await run(w.crawl())
    assert f"{SITE}/nofollow" in w.asked()
    assert f"{SITE}/nf-child" not in w.asked()


async def test_a_duplicate_page_has_its_links_ignored() -> None:
    w = site()
    outcomes = await run(w.crawl())
    kinds = {o.url.text: o.kind for o in outcomes}
    assert kinds[f"{SITE}/d1/child"] == "item"
    assert f"{SITE}/d2/child" not in w.asked()
    first = next(o for o in outcomes if o.url.text == f"{SITE}/d1/")
    second = next(o for o in outcomes if o.url.text == f"{SITE}/d2/")
    assert first.revision == second.revision


async def test_the_first_copy_crawled_is_the_item_even_when_a_later_one_ranks_first() -> None:
    # "/a-much-longer-path" is crawled first; "/b" has the same body and the shorter text, so it
    # is the group's representative, but a duplicate is decided by crawl order (decision 8)
    body = html(title="Same")
    w = web(
        {
            f"{SITE}/": html("/a-much-longer-path", "/b", title="Home"),
            f"{SITE}/a-much-longer-path": body,
            f"{SITE}/b": body,
        }
    )
    kinds = {o.url.text: o.kind for o in await run(w.crawl())}
    assert kinds[f"{SITE}/a-much-longer-path"] == "item"
    assert kinds[f"{SITE}/b"] == "duplicate"


async def test_a_link_smuggled_past_a_skipped_tag_still_meets_scope_and_robots() -> None:
    # security review: markup after a tag longer than MAX_TAG_CHARS is read best-effort; the links
    # it yields are candidates like any other, so an out-of-scope or disallowed one is not asked
    smuggled = '> <a href="https://far.test/x">x</a><a href="/private/y">y</a><a href="/ok">o</a>'
    long_tag = "<a title='" + "p" * MAX_TAG_CHARS + smuggled + "'>t</a>"
    w = web(
        {
            f"{SITE}/robots.txt": text("User-agent: *\nDisallow: /private/\n"),
            f"{SITE}/": html(title="Home", body=long_tag),
            f"{SITE}/ok": html(title="Ok"),
            f"{SITE}/private/y": html(title="Private"),
            f"{FAR}/x": html(title="Far"),
        }
    )
    crawl = w.crawl()
    kinds = {o.url.text: o.kind for o in await run(crawl)}
    assert kinds == {f"{SITE}/": "item", f"{SITE}/ok": "item"}
    assert f"{FAR}/x" not in w.asked()
    assert f"{SITE}/private/y" not in w.asked()
    counts = crawl.report().counts
    assert counts["out_of_scope"] == 1
    assert counts["robots_disallowed"] == 1


@pytest.mark.parametrize("disallowed", [False, True])
async def test_a_redirect_to_an_origin_not_yet_loaded_loads_its_robots_first(
    disallowed: bool,
) -> None:
    # criterion 14 (4): the final URL of a redirect is offered only after its origin's robots.txt
    # is loaded; other.test is reached only through the redirect
    rules = "User-agent: *\nDisallow: /landing\n" if disallowed else "User-agent: *\nAllow: /\n"
    w = web(
        {
            f"{SITE}/": html("/hop", title="Home"),
            f"{SITE}/hop": redirect(f"{OTHER}/landing"),
            f"{OTHER}/robots.txt": text(rules),
            f"{OTHER}/landing": html(title="Landing"),
        },
        {"include": [{"host": "site.test"}, {"host": "other.test"}]},
    )
    crawl = w.crawl()
    kinds = {o.url.text: o.kind for o in await run(crawl)}
    asked = w.asked()
    assert kinds[f"{SITE}/hop"] == "redirected"
    # the fetch layer follows the redirect within the request for /hop (criterion 4, "keeping the
    # fetch layer's redirect limit"); only the popped request for the final URL is the crawl's own
    hop_end = asked.index(f"{SITE}/hop") + 1
    assert asked[hop_end] == f"{OTHER}/landing"
    after_hop = asked[hop_end + 1 :]
    if disallowed:
        assert after_hop == [f"{OTHER}/robots.txt"]
        assert f"{OTHER}/landing" not in kinds
        assert crawl.report().counts["robots_disallowed"] == 1
    else:
        assert after_hop == [f"{OTHER}/robots.txt", f"{OTHER}/landing"]
        assert kinds[f"{OTHER}/landing"] == "item"
    assert crawl.report().transient is False


@pytest.mark.parametrize("media_type", ["application/xhtml+xml", "text/html"])
async def test_an_xhtml_page_is_html(media_type: str) -> None:
    page = html("/child", title="X")
    typed = Page(200, (("Content-Type", f"{media_type}; charset=utf-8"),), page.body)
    w = web({f"{SITE}/": typed, f"{SITE}/child": html(title="Child")})
    outcomes = await run(w.crawl())
    assert [(o.url.text, o.kind) for o in outcomes] == [
        (f"{SITE}/", "item"),
        (f"{SITE}/child", "item"),
    ]
    assert outcomes[0].media_type == media_type


async def test_a_second_pass_gives_the_same_outcomes_in_the_same_order() -> None:
    w = site()
    first = summary(await run(w.crawl()))
    second = summary(await run(w.crawl()))
    assert first == second
    other = site()
    assert summary(await run(other.crawl())) == first


async def test_politeness_waits_are_never_skipped() -> None:
    w = site(min_delay_seconds=2)
    outcomes = await run(w.crawl())
    assert len(outcomes) > 20
    assert w.clock.slept
    assert all(seconds > 0 for seconds in w.clock.slept)
    assert len(w.transport.timeline) == len(w.asked())
    assert spacing_ok(w, 2.0)
    assert not spacing_ok(w, 2.5)


async def test_a_robots_crawl_delay_is_honoured() -> None:
    pages = site_pages()
    pages[f"{SITE}/robots.txt"] = text("User-agent: *\nCrawl-delay: 7\nDisallow: /private/\n")
    w = web(pages, SCOPE | {"max_depth": 1})
    await run(w.crawl())
    on_site = [url for url in w.asked() if url.startswith(SITE)]
    assert len(on_site) > 3
    assert 7.0 in w.clock.slept
    assert spacing_ok(w, 7.0)
    assert not spacing_ok(w, 7.5)


async def test_the_pass_must_be_started_once() -> None:
    w = site()
    crawl = w.crawl()
    with pytest.raises(connector_api.InvalidValue):
        await crawl.step()
    with pytest.raises(connector_api.InvalidValue):
        crawl.report()
    await crawl.start()
    with pytest.raises(connector_api.InvalidValue):
        await crawl.start()


async def test_the_pass_checks_its_arguments() -> None:
    w = site()
    with pytest.raises(connector_api.InvalidValue):
        Pass(w.source, w.source.config)  # type: ignore[arg-type]


async def test_an_unexpected_error_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    class Boom(Exception):
        pass

    async def explode(*args: object, **kwargs: object) -> None:
        raise Boom

    w = site()
    crawl = w.crawl()
    await crawl.start()
    monkeypatch.setattr(page_read_module, "read_page", explode)
    with pytest.raises(Boom):
        await crawl.step()


async def test_links_resolve_against_a_base_and_a_base_cannot_widen_scope() -> None:
    pages = {
        f"{SITE}/": html("x", "y", head=f'<base href="{FAR}/elsewhere/">'),
        f"{SITE}/sub/": html("z", head='<base href="/other/">'),
    }
    w = web(pages, {"seeds": [{"url": f"{SITE}/"}, {"url": f"{SITE}/sub/"}]})
    w.transport.pages[f"{SITE}/other/z"] = html(title="Z")
    crawl = w.crawl()
    outcomes = await run(crawl)
    assert [o.url.text for o in outcomes] == [f"{SITE}/", f"{SITE}/sub/", f"{SITE}/other/z"]
    assert crawl.report().counts["out_of_scope"] == 2
    assert not any(url.startswith(FAR) for url in w.asked())


async def test_status_and_too_large_pages_on_the_pass() -> None:
    pages = {
        f"{SITE}/": html("/gone", "/big"),
        f"{SITE}/gone": status(404),
        f"{SITE}/big": text("x" * 5000),
    }
    w = web(pages, max_item_bytes=1000)
    outcomes = await run(w.crawl())
    assert [(o.url.text, o.kind) for o in outcomes] == [
        (f"{SITE}/", "item"),
        (f"{SITE}/gone", "gone"),
        (f"{SITE}/big", "too_large"),
    ]
