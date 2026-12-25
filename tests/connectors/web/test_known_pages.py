"""M12-53: the known pages that a pass did not reach, through ``WebConnector.discover``.

The replay site of ``crawl_support`` and a view of known items the test fills; no service. What the
engine makes of the listing is in ``test_known_pages_engine`` and ``test_known_pages_failures``.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any

import pytest

from brain.connectors.web import budget_calc, html_policy, observation_calc, sitemap_policy
from brain.connectors.web import site_rules as rules_module
from brain.connectors.web.budget_calc import charge
from brain.connectors.web.connector import WebConnector
from brain.connectors.web.identity_policy import item_path, revision_of
from brain.connectors.web.page_policy import CrawlIncomplete
from brain.connectors.web.robots_policy import MAX_ROBOTS_SITEMAPS
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api

from .crawl_support import (
    HTML,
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
from .known_support import BOTH, OTHER, ChangingTransport, changing, sitemap, sitemap_index

pytestmark = pytest.mark.anyio

FAR = f"{SITE}/far"
CUT: dict[str, Any] = {"max_depth": 0}  # "/" is read, and any link on it is too deep
MAPS: dict[str, Any] = {"sitemaps": [{"url": f"{SITE}/map.xml"}]}
LOOP = "/x" * 4
Listing = dict[str, tuple[str, str | None]]


def site(
    pages: Mapping[str, Page] | None = None, config: Mapping[str, Any] = CUT, **options: Any
) -> Web:
    """``/`` links ``/cut``, and ``/far`` is linked from nowhere; ``pages`` by path on top."""
    served = {"/": html("/cut", title="Home"), "/cut": html(title="Cut"), "/far": html(title="Far")}
    served |= pages or {}
    whole = {(SITE + path if path.startswith("/") else path): page for path, page in served.items()}
    return web(whole, config, transport_type=ChangingTransport, **options)


async def discover(w: Web) -> connector_api.Discovery:
    return await w.connector().discover(w.source)


def listed(found: connector_api.Discovery) -> Listing:
    items: Listing = {i.ref.external_id: (i.status, i.reason) for i in found.items}
    assert len(items) == len(found.items)  # each address once
    return items


def ref(address: str) -> connector_api.ItemRef:
    url = normalise(address)
    assert isinstance(url, WebUrl)
    return connector_api.ItemRef(address, item_path(url), None)


def limit_origins(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(rules_module, "MAX_ORIGINS", 1)


def limit_urls(patch: pytest.MonkeyPatch) -> None:
    seed = normalise(f"{SITE}/")
    assert isinstance(seed, WebUrl)
    patch.setattr(budget_calc, "CRAWL_URL_BYTES", charge(seed))


Case = tuple[dict[str, Page], dict[str, Any], Callable[[pytest.MonkeyPatch], None] | None, str]
BIG = text("x" * 6000)
WAYS: dict[str, Case] = {
    "page_limit": ({"/": html("/cut", "/b")}, {"max_pages": 2}, None, "page_limit"),
    "too_deep": ({}, {"max_depth": 0}, None, "too_deep"),
    "origin_limit": ({"/": html(f"{OTHER}/o")}, {"include": BOTH}, limit_origins, "origin_limit"),
    "url_budget": ({}, {}, limit_urls, "url_budget"),
    "query_variants": (
        {"/": html("/q?a=1", "/q?a=2"), "/q?a=1": html(title="Q")},
        {"max_query_variants": 1},
        None,
        "query_variants",
    ),
    "trap_segments": ({"/": html("/s" * 65)}, {}, None, "trap_segments"),
    "trap_repeat": ({"/": html(LOOP)}, {}, None, "trap_repeat"),
    "too_large": ({"/cut": BIG}, {}, None, "too_large"),
    "fetch_refused": (
        {"/": html("/cut", "/odd"), "/odd": redirect("http://site.test/plain")},
        {},
        None,
        "fetch_refused",
    ),
    "links_truncated": (
        {"/": html("/cut", "/far")},
        {},
        lambda patch: patch.setattr(html_policy, "MAX_LINKS_PER_PAGE", 1),
        "links_truncated",
    ),
    "sitemap_failed": ({"/map.xml": status(404)}, MAPS, None, "sitemap_failed"),
    "sitemap_too_large": ({"/map.xml": BIG}, MAPS, None, "sitemap_too_large"),
    "sitemap_invalid": ({"/map.xml": text("<urlset><url>")}, MAPS, None, "sitemap_invalid"),
    "sitemap without robots.txt": (
        {f"{OTHER}/map.xml": sitemap("/far"), f"{OTHER}/robots.txt": status(503)},
        {"include": BOTH, "sitemaps": [{"url": f"{OTHER}/map.xml"}]},
        None,
        "sitemap_failed",
    ),
    "sitemap over the origins": (
        {f"{OTHER}/map.xml": sitemap("/far")},
        {"include": BOTH, "sitemaps": [{"url": f"{OTHER}/map.xml"}]},
        limit_origins,
        "sitemap_limit",
    ),
    "sitemap that redirects out of scope": (
        {
            "/map.xml": redirect("https://third.test/map.xml"),
            "https://third.test/map.xml": sitemap("/far"),
        },
        MAPS,
        None,
        "sitemap_failed",
    ),
    "sitemap index in an index": (
        {
            "/map.xml": sitemap_index("/two.xml"),
            "/two.xml": sitemap_index("/three.xml"),
            "/three.xml": sitemap("/far"),
        },
        MAPS,
        None,
        "sitemap_nested",
    ),
    "sitemap lines past the bound": (
        {
            "/robots.txt": text(
                "User-agent: *\nAllow: /\n"
                + "".join(f"Sitemap: {SITE}/{n}.xml\n" for n in range(MAX_ROBOTS_SITEMAPS + 1))
            ),
            **{f"/{n}.xml": sitemap("/cut") for n in range(MAX_ROBOTS_SITEMAPS)},
            f"/{MAX_ROBOTS_SITEMAPS}.xml": sitemap("/far"),
        },
        {"max_sitemaps": MAX_ROBOTS_SITEMAPS + 1},
        None,
        "sitemap_limit",
    ),
    "sitemap_truncated": (
        {"/map.xml": sitemap("/cut", "/far")},
        MAPS,
        lambda patch: patch.setattr(sitemap_policy, "MAX_SITEMAP_ENTRIES", 1),
        "sitemap_truncated",
    ),
    "sitemap_limit": (
        {"/map.xml": sitemap("/cut"), "/more.xml": sitemap("/far")},
        {"sitemaps": [*MAPS["sitemaps"], {"url": f"{SITE}/more.xml"}], "max_sitemaps": 1},
        None,
        "sitemap_limit",
    ),
}


@pytest.mark.parametrize("way", WAYS)
async def test_each_way_a_pass_is_incomplete(way: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Criterion 2."""
    pages, config, patch, reason = WAYS[way]
    w = site(pages, config, max_item_bytes=5000)
    known = [f"{SITE}/", f"{SITE}/cut", FAR]
    w.view.add(*known)
    if patch is not None:
        patch(monkeypatch)
    crawl = w.crawl()
    await crawl.start()
    while await crawl.step() is not None:
        pass
    assert reason in crawl.report().counts
    assert not crawl.report().transient
    w.reset_requests()
    found = await discover(w)
    assert found.partial is True
    assert set(known) <= set(listed(found))
    assert listed(found)[FAR] == ("available", None)
    far = next(item for item in found.items if item.ref.external_id == FAR)
    assert far.ref == connector_api.ItemRef(
        FAR, "site.test/far", revision_of(w.transport.pages[FAR].body)
    )
    assert far.collection_id == SITE in {c.external_id for c in found.collections}
    assert w.asked().count(FAR) == 1


TRANSIENT: dict[str, dict[str, Page]] = {
    "a page at 503": {"/cut": status(503)},
    "a host given up": {"/cut": status(503, (("Retry-After", "301"),))},
    "no robots.txt": {"/": html("/cut", f"{OTHER}/o"), f"{OTHER}/robots.txt": status(500)},
}


@pytest.mark.parametrize("case", TRANSIENT)
async def test_after_a_transient_failure_no_known_page_is_asked(case: str) -> None:
    """Criterion 3."""
    w = site(TRANSIENT[case], {"max_pages": 2, "include": BOTH})
    w.view.add(FAR)
    with pytest.raises(CrawlIncomplete):
        await discover(w)
    assert FAR not in w.asked()
    assert w.view.reads == 2  # once whole, at the start of the pass (M12-68)


async def test_a_complete_pass_asks_for_nothing_more() -> None:
    """Criteria 7 and 9: pages that answered 404, 403, ``noindex`` or a redirect were seen."""
    pages = {
        "/": html("/gone", "/shut", "/no", "/moved", "/cut"),
        "/gone": status(404),
        "/shut": status(403),
        "/no": html("/far", head='<meta name="robots" content="noindex">'),
        "/moved": redirect("/cut"),
    }
    w = site(pages, {})
    w.view.add(FAR)
    found = await discover(w)
    assert found.partial is False
    assert set(listed(found)) == {f"{SITE}/", f"{SITE}/cut"}
    assert w.view.reads == 2  # once whole, at the start of the pass (M12-68)
    assert FAR not in w.asked()


NOINDEX = '<meta name="robots" content="noindex">'
SEEN: dict[str, tuple[Page, tuple[str, str | None] | None]] = {
    "404": (status(404), None),
    "410": (status(410), None),
    "401": (status(401), None),
    "403": (status(403), None),
    "noindex in the page": (html(title="N", head=NOINDEX), None),
    "noindex in the header": (
        Page(200, (("Content-Type", HTML), ("X-Robots-Tag", "noindex")), b"n"),
        None,
    ),
    "redirect in scope": (redirect("/target"), None),
    "redirect out of scope": (redirect("https://third.test/x"), None),
    "a duplicate": (html("/cut", title="Home"), None),
    "too large": (BIG, ("skipped", "too_large")),
    "redirect to a refused address": (redirect("http://site.test/plain"), None),  # M12-48
    "readable": (html("/new", title="Other"), ("available", None)),
}
DENIED = {"401", "403"}


@pytest.mark.parametrize("offered", [False, True], ids=["never offered", "refused for a budget"])
@pytest.mark.parametrize("case", SEEN)
async def test_the_answer_of_a_known_page(case: str, offered: bool) -> None:
    """Criterion 4: the listing and the evidence. ``/cut`` was offered and is too deep."""
    page, expected = SEEN[case]
    address = f"{SITE}/cut" if offered else FAR
    others = {"/target": html(title="T"), "https://third.test/x": html(title="X")}
    w = site({"/cut": html(title="Cut"), **others, address: page}, max_item_bytes=2000)
    w.view.add(address)
    connector = w.connector()
    found = await connector.discover(w.source)
    expected_listing: Listing = {f"{SITE}/": ("available", None)}
    if not offered:  # nothing knows it with a revision, so today's rule names it
        expected_listing[f"{SITE}/cut"] = ("skipped", "too_deep")
    if expected is not None:
        expected_listing[address] = expected
    assert listed(found) == expected_listing
    assert f"{SITE}/new" not in w.asked()  # neither a link nor a redirect's target is taken up
    w.reset_requests()
    if case in ("readable", "a duplicate"):
        evidence = await connector.permissions(w.source, ref(address))
        assert {p.value for p in evidence.principals} == {connector_api.PUBLIC}
    else:
        error: type[Exception] = connector_api.PermissionUnknown
        if expected is None:
            error = connector_api.ItemDenied if case in DENIED else connector_api.ItemGone
        with pytest.raises(error):
            await connector.permissions(w.source, ref(address))
    assert w.asked() == []


async def test_what_was_known_is_no_evidence() -> None:
    """Criterion 4, D5: the view says ``public``, the page's answer decides."""
    w = site({"/far": status(503)})
    w.view.add(FAR)
    connector = w.connector()
    assert listed(await connector.discover(w.source))[FAR] == ("skipped", "fetch_failed")
    with pytest.raises(connector_api.PermissionUnknown):
        await connector.permissions(w.source, ref(FAR))


async def test_an_item_without_a_revision_makes_no_request() -> None:
    """Criterion 9 and decision 7: it is named only as an address that a budget refused."""
    w = site()
    w.view.add(FAR, f"{SITE}/cut", revision=None)
    assert listed(await discover(w)) == {
        f"{SITE}/": ("available", None),
        f"{SITE}/cut": ("skipped", "too_deep"),
    }
    assert FAR not in w.asked()


@pytest.mark.parametrize("cut_after", [0, 1, 3, 4])
async def test_a_view_that_cannot_answer_ends_discover(
    cut_after: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 9: also at the second page; three reads are those at the start (M12-68)."""
    monkeypatch.setattr(connector_api, "MAX_KNOWN_PAGE", 1)
    w = site()
    w.view.add(FAR, f"{SITE}/cut")
    w.view.cut_after = cut_after
    with pytest.raises(connector_api.KnownItemsUnavailable):
        await discover(w)
    assert not {FAR, f"{SITE}/cut"} & set(w.asked())


async def test_a_view_of_several_pages_is_read_to_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connector_api, "MAX_KNOWN_PAGE", 2)
    pages = {f"/k{n}": html(title=f"K{n}") for n in range(5)}
    w = site(pages)
    w.view.add(*(SITE + path for path in pages))
    assert {SITE + path for path in pages} <= set(listed(await discover(w)))
    assert w.view.reads == 8  # and once at the start of the pass (M12-68)


async def test_permissions_asks_for_no_page_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Criterion 9: also with more known pages than a call's observations are kept, some of them
    left unasked."""
    monkeypatch.setattr(observation_calc, "MAX_CALL_OBSERVATIONS", 2)
    pages = {f"/k{n}": html(title=f"K{n}") for n in range(9)}
    w = site(pages | {"/k1": status(500)}, {"max_pages": 5, "max_depth": 0})
    w.view.add(*(SITE + path for path in pages))
    connector = w.connector()
    found = await connector.discover(w.source)
    assert sorted(reason for _, reason in listed(found).values() if reason) == [
        "fetch_failed",
        *["page_limit"] * 4,
        "too_deep",
    ]
    w.reset_requests()
    public = 0
    for item in found.items:
        if item.reason == "too_deep":  # an address, no known page
            continue
        try:
            await connector.permissions(w.source, item.ref)
            public += 1
        except connector_api.PermissionUnknown:
            assert item.status == "skipped"
    assert public == 5  # "/" and four of the five that were asked
    assert w.asked() == []


async def test_two_known_pages_with_one_content_are_one_item() -> None:
    same = html(title="Same")
    w = site({"/far": same, "/far2": same})
    w.view.add(FAR, f"{FAR}2")
    assert set(listed(await discover(w))) == {f"{SITE}/", f"{SITE}/cut", FAR}


# --- the page of the pass that is asked again ---


async def again(changed: Page, dup: bool = False) -> tuple[Web, connector_api.Discovery]:
    """``/far`` fails, so ``/`` is asked again before ``/far2``: it holds ``changed`` then."""
    w = site({"/far": status(503), "/far2": html(title="Far 2"), "/cut": html(title="Cut")})
    if dup:
        w.transport.pages[f"{SITE}/dup"] = w.transport.pages[f"{SITE}/"]
        w.view.add(f"{SITE}/dup")
    w.view.add(FAR, f"{FAR}2")

    def change() -> None:
        w.transport.pages[f"{SITE}/"] = changed

    changing(w).before[FAR] = change
    found = await discover(w)
    assert w.asked().count(f"{SITE}/") == 2
    assert w.asked()[-2:] == [f"{SITE}/", f"{FAR}2"]
    assert listed(found)[f"{FAR}2"] == ("available", None)
    return w, found


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (html("/cut", title="Home"), ("available", None)),
        (html(title="Another home"), ("available", None)),
        (status(401), None),
        (status(404), None),
        (html(head=NOINDEX), None),
        (status(500), ("skipped", "fetch_failed")),
    ],
    ids=["the same", "changed", "401", "404", "noindex", "500"],
)
async def test_the_new_answer_of_the_page_asked_between(
    changed: Page, expected: tuple[str, str | None] | None
) -> None:
    """Decision 3: a newer observation counts, whatever it says."""
    w, found = await again(changed)
    assert listed(found).get(f"{SITE}/") == expected
    if expected == ("available", None):
        home = next(item for item in found.items if item.ref.external_id == f"{SITE}/")
        assert home.source_revision == revision_of(w.transport.pages[f"{SITE}/"].body)


@pytest.mark.parametrize("changed", [status(401), html(title="Another home")], ids=["401", "new"])
async def test_a_duplicate_takes_the_place_of_a_page_that_changed_since(changed: Page) -> None:
    """``/dup`` answered 200 with the content that ``/`` had: it is the only page with it now, and
    nothing else but the page that is gone may go (criterion 6)."""
    w, found = await again(changed, dup=True)
    assert listed(found)[f"{SITE}/dup"] == ("available", None)
    dup = next(item for item in found.items if item.ref.external_id == f"{SITE}/dup")
    assert dup.source_revision == revision_of(w.transport.pages[f"{SITE}/dup"].body)


async def test_a_duplicate_stays_one_when_the_page_is_unchanged() -> None:
    _, found = await again(html("/cut", title="Home"), dup=True)
    assert f"{SITE}/dup" not in listed(found)


async def test_a_page_that_is_gone_is_not_asked_between_again() -> None:
    """The next page that the run could read takes its place."""
    failing = {f"/k{n}": status(503) for n in range(3)}
    w = site({"/": html("/b", "/cut"), "/b": html("/c"), "/c": html(), **failing}, {"max_depth": 1})
    w.view.add(*(SITE + path for path in failing))

    def gone() -> None:
        w.transport.pages[f"{SITE}/"] = status(404)

    changing(w).before[f"{SITE}/k0"] = gone
    found = await discover(w)
    assert w.asked().count(f"{SITE}/") == 2
    assert w.asked().count(f"{SITE}/b") == 2
    assert f"{SITE}/" not in listed(found)
    assert listed(found)[f"{SITE}/k2"] == ("skipped", "fetch_failed")


async def test_a_page_that_robots_txt_disallows_by_now_is_not_asked() -> None:
    """The run can outlast the robots.txt it began with: the rules are read again."""
    w = site({"/k1": html(title="K1"), "/k2": html(title="K2")})
    w.view.add(FAR, f"{SITE}/k1", f"{SITE}/k2")

    def a_day_later() -> None:
        w.clock.wall += timedelta(hours=25)
        w.transport.pages[f"{SITE}/robots.txt"] = text("User-agent: *\nDisallow: /k1\n")

    changing(w).before[FAR] = a_day_later
    found = await discover(w)
    assert w.asked()[-3:] == [FAR, f"{SITE}/robots.txt", f"{SITE}/k2"]
    assert f"{SITE}/k1" not in listed(found)


async def test_dead_ports_of_a_host_do_not_give_it_up() -> None:
    """The robots.txt of two of its origins fails, three times each; its page is asked for."""
    dead = [f"{SITE}:{port}/a" for port in (8080, 8081)]
    ports = [443, 8080, 8081]
    pages = {address.replace("/a", "/robots.txt"): status(503) for address in dead}
    include = [{"host": "site.test", "port": port} for port in ports]
    w = site(pages, CUT | {"include": include}, fetch_ports=ports)
    w.view.add(*dead, FAR)
    found = listed(await discover(w))
    assert found[FAR] == found[f"{SITE}/"] == ("available", None)
    assert [found[address] for address in dead] == [("skipped", "fetch_failed")] * 2
    assert not set(dead) & set(w.asked())


async def test_a_page_that_robots_txt_disallows_by_now_is_not_asked_between() -> None:
    """Nor listed. Its duplicate takes its place, and the next page of the host is asked."""
    same = html("/cut", title="Home")
    w = site({"/a": html(title="A"), "/dup": same, "/far": status(503), "/far2": html(title="2")})
    w.view.add(f"{SITE}/a", f"{SITE}/dup", FAR, f"{FAR}2")

    def a_day_later() -> None:
        w.clock.wall += timedelta(hours=25)
        w.transport.pages[f"{SITE}/robots.txt"] = text("User-agent: *\nDisallow: /$\n")

    changing(w).before[f"{SITE}/dup"] = a_day_later
    found = listed(await discover(w))
    robots = f"{SITE}/robots.txt"
    order = [robots, f"{SITE}/", f"{SITE}/a", f"{SITE}/dup", robots, *[FAR] * 3, f"{SITE}/a"]
    assert w.asked() == [*order, f"{FAR}2"]
    assert f"{SITE}/" not in found
    assert found[f"{SITE}/a"] == found[f"{SITE}/dup"] == found[f"{FAR}2"] == ("available", None)


async def test_the_robots_txt_that_disallows_it_is_the_answer_of_the_host() -> None:
    """Read again after the back-off, it sets the count back: no further page is asked between."""
    w = site({"/a": html(title="A"), "/far": status(503), "/far2": html(title="Far 2")})
    w.view.add(f"{SITE}/a", FAR, f"{FAR}2")

    def a_day_later() -> None:
        w.clock.wall += timedelta(hours=25)
        w.transport.pages[f"{SITE}/robots.txt"] = text("User-agent: *\nDisallow: /$\n")

    changing(w).before[FAR] = a_day_later
    found = listed(await discover(w))
    assert w.asked()[-2:] == [f"{SITE}/robots.txt", f"{FAR}2"]
    assert w.asked().count(f"{SITE}/") == w.asked().count(f"{SITE}/a") == 1
    assert f"{SITE}/" not in found
    assert found[f"{SITE}/a"] == found[f"{FAR}2"] == ("available", None)


# --- politeness, cancellation, silence ---


async def test_the_requests_are_spaced_and_never_two_at_once() -> None:
    """Criterion 10."""
    pages = {f"/k{n}": html(title=f"K{n}") for n in range(4)}
    robots = {"/robots.txt": text("User-agent: *\nAllow: /\nCrawl-delay: 7\n")}
    w = site(pages | robots)
    w.view.add(*(SITE + path for path in pages))
    await discover(w)
    assert spacing_ok(w, 7)
    asked = [url for url, _, _ in w.transport.timeline]
    assert asked == [f"{SITE}/robots.txt", f"{SITE}/", *(SITE + path for path in pages)]
    times = [at for _, at, _ in w.transport.timeline]
    assert [b - a for a, b in itertools.pairwise(times)] == [7.0] * 5


async def test_cancelled_while_asking_it_leaves_no_task() -> None:
    """Criterion 10."""
    w = site({"/far2": html()})
    w.view.add(FAR, f"{FAR}2")
    waiting = asyncio.Event()

    async def sleep(seconds: float) -> None:
        """The first wait is that after the failure of ``/far``."""
        waiting.set()
        await asyncio.Event().wait()

    changing(w).failing[FAR] = "timeout"
    connector = WebConnector(clock=w.clock.clock, sleep=sleep, wall_clock=w.clock.wall_clock)
    before = asyncio.all_tasks()
    task = asyncio.create_task(connector.discover(w.source))
    await asyncio.wait_for(waiting.wait(), 10)
    assert w.asked()[-1] == FAR
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert asyncio.all_tasks() == before
    assert f"{FAR}2" not in w.asked()


@pytest.mark.parametrize(
    "answer", [Page(200, (("Content-Type", HTML),), b"CANARY"), status(500), None]
)
async def test_a_known_page_leaves_no_trace(
    answer: Page | None, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """Criterion 13. ``None``: the page is left unasked, which logs the warning."""
    caplog.set_level(logging.DEBUG)
    addresses = [f"{SITE}/{name}-CANARY" for name in "ab"]
    pages = {address: answer or html(title="CANARY") for address in addresses}
    if answer is not None and answer.status == 200:  # two contents
        pages[addresses[1]] = html(title="CANARY", body="CANARY")
    config = {"max_pages": 1, "max_depth": 0} if answer is None else CUT
    w = site(pages, config)
    w.view.add(*addresses)
    connector = w.connector()
    found = await connector.discover(w.source)
    assert set(addresses) <= set(listed(found))
    for address in addresses:
        error: BaseException | None = None
        try:
            await connector.permissions(w.source, ref(address))
        except connector_api.ConnectorError as raised:
            error = raised
        assert (error is None) is (listed(found)[address][0] == "available")
        assert "CANARY" not in f"{error!s}{error!r}{getattr(error, '__context__', None)!r}"
    logged = "".join(f"{x.getMessage()} {x.exc_text} {x.__dict__}" for x in caplog.records)
    assert ("web known pages left unasked" in logged) is (answer is None)
    captured = capsys.readouterr()
    assert "CANARY" not in logged + captured.out + captured.err
    assert "site.test" not in logged


async def test_robots_txt_is_asked_once_for_an_origin_the_pass_did_not_meet() -> None:
    pages = {f"{OTHER}/a": html(title="A"), f"{OTHER}/b": html(title="B")}
    w = site(pages, CUT | {"include": BOTH})
    w.view.add(*pages)
    assert set(pages) <= set(listed(await discover(w)))
    assert w.asked().count(f"{OTHER}/robots.txt") == 1
    assert w.transport.pages[f"{OTHER}/robots.txt"] == ROBOTS_OPEN
