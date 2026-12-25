"""Criterion 6 of M04-4: one outcome per popped URL, on the replay fetcher.

Every host is under ``.test`` and every page is synthetic. Each case serves one seed page (and,
for redirects, its target) and runs a whole pass.
"""

from __future__ import annotations

import pytest

from brain.connectors.web import page_policy
from brain.connectors.web.page_policy import (
    DELETIONS,
    GONE,
    OUTCOMES,
    READABLE,
    REASON_OF,
    PageOutcome,
    header_directives,
    header_flags,
    status_outcome,
)
from brain.connectors.web.politeness_calc import MAX_ATTEMPTS
from brain.core import connector_api

from .crawl_support import ROBOTS_OPEN, SHUT, SITE, Page, html, redirect, status, text, web
from .site_support import START

pytestmark = pytest.mark.anyio

SEED = f"{SITE}/page"
XRT = "X-Robots-Tag"


async def outcomes_of(
    pages: dict[str, Page], max_item_bytes: int = 1_000_000
) -> tuple[list[PageOutcome], dict[str, int]]:
    w = web(pages, {"seeds": [{"url": SEED}]}, max_item_bytes=max_item_bytes)
    crawl = w.crawl()
    await crawl.start()
    found = []
    while (outcome := await crawl.step()) is not None:
        found.append(outcome)
    return found, dict(crawl.report().counts)


async def first(page: Page, **extra: Page) -> tuple[PageOutcome, dict[str, int]]:
    pages = {SEED: page} | {f"{SITE}/{name}": value for name, value in extra.items()}
    found, counts = await outcomes_of(pages)
    return found[0], counts


def with_headers(page: Page, *headers: tuple[str, str]) -> Page:
    return Page(page.status, page.headers + headers, page.body)


async def test_item() -> None:
    outcome, counts = await first(html(title="T"))
    assert outcome.kind == "item"
    assert outcome.revision is not None
    assert outcome.revision.startswith("sha256:")
    assert outcome.title == "T"
    assert outcome.media_type == "text/html"
    assert outcome.content is not None
    assert outcome.observed_at == START
    assert outcome.depth == 0
    assert counts == {}


@pytest.mark.parametrize("code", [200, 203, 206, 299])
async def test_any_2xx_is_an_item(code: int) -> None:
    outcome, _ = await first(Page(code, (("Content-Type", "text/plain"),), b"body"))
    assert outcome.kind == "item"
    assert outcome.title is None
    assert outcome.media_type == "text/plain"


async def test_a_body_without_media_type() -> None:
    outcome, _ = await first(Page(200, (), b"\x00\x01"))
    assert outcome.kind == "item"
    assert outcome.media_type == "application/octet-stream"


async def test_duplicate() -> None:
    body = html("/copy", title="Same")
    pages = {SEED: body, f"{SITE}/copy": Page(body.status, body.headers, body.body)}
    found, counts = await outcomes_of(pages)
    assert [o.kind for o in found] == ["item", "duplicate"]
    assert found[1].revision == found[0].revision
    assert found[1].content is None
    assert counts == {"duplicate_content": 1}


@pytest.mark.parametrize(
    "page",
    [
        html(head='<meta name="robots" content="noindex">'),
        html(head='<meta name="robots" content="none">'),
        html(head='<meta name="brain" content="NOINDEX">'),
        with_headers(text("plain"), (XRT, "noindex")),
        with_headers(text("plain"), (XRT, "brain: noindex")),
        with_headers(text("plain"), (XRT, "NoIndex")),
        with_headers(text("plain"), (XRT, "none")),
        with_headers(text("plain"), (XRT, "nofollow"), (XRT, "noindex")),
        with_headers(text("plain"), (XRT, "other: nofollow, brain: noarchive, noindex")),
    ],
)
async def test_noindex(page: Page) -> None:
    outcome, counts = await first(page)
    assert outcome.kind == "noindex"
    assert outcome.revision is None
    assert outcome.content is None
    assert counts == {"noindex": 1}


@pytest.mark.parametrize(
    "page",
    [
        with_headers(text("plain"), (XRT, "other: noindex")),
        with_headers(text("plain"), (XRT, "otherbot: noindex, nofollow")),
        with_headers(text("plain"), (XRT, "unavailable_after: 2026-01-01")),
        with_headers(text("plain"), (XRT, "noarchive, nosnippet")),
        html(head='<meta name="otherbot" content="noindex">'),
    ],
)
async def test_directives_for_other_agents_are_ignored(page: Page) -> None:
    outcome, _ = await first(page)
    assert outcome.kind == "item"


async def test_nofollow_header_keeps_the_item_but_follows_no_link() -> None:
    page = with_headers(html("/child"), (XRT, "brain: nofollow"))
    found, _ = await outcomes_of({SEED: page, f"{SITE}/child": html()})
    assert [o.kind for o in found] == ["item"]


async def test_a_noindex_page_has_no_links_followed() -> None:
    page = html("/child", head='<meta name="robots" content="noindex">')
    found, _ = await outcomes_of({SEED: page, f"{SITE}/child": html()})
    assert [o.kind for o in found] == ["noindex"]


async def test_redirected() -> None:
    found, counts = await outcomes_of({SEED: redirect("/target"), f"{SITE}/target": html()})
    assert [(o.url.text, o.kind) for o in found] == [
        (SEED, "redirected"),
        (f"{SITE}/target", "item"),
    ]
    assert counts == {"redirected": 1}


async def test_redirected_out_of_scope() -> None:
    pages = {SEED: redirect("https://far.test/x"), "https://far.test/x": html()}
    found, counts = await outcomes_of(pages)
    assert [o.kind for o in found] == ["redirected"]
    assert counts["redirected"] == 1
    assert counts["redirect_out_of_scope"] == 1
    assert counts["out_of_scope"] == 1


async def test_a_redirect_chain_ending_in_404_is_redirected() -> None:
    pages = {SEED: redirect("/hop"), f"{SITE}/hop": redirect("/end"), f"{SITE}/end": status(404)}
    found, counts = await outcomes_of(pages)
    assert [(o.url.text, o.kind) for o in found] == [(SEED, "redirected"), (f"{SITE}/end", "gone")]
    assert counts == {"redirected": 1, "gone": 1}


@pytest.mark.parametrize(
    ("code", "kind"), [(404, "gone"), (410, "gone"), (401, "denied"), (403, "denied")]
)
async def test_gone_and_denied(code: int, kind: str) -> None:
    outcome, counts = await first(status(code, body=b"<a href='/x'>x</a>"))
    assert outcome.kind == kind
    assert counts == {kind: 1}


async def test_too_large() -> None:
    w_pages = {SEED: text("x" * 2000)}
    found, counts = await outcomes_of(w_pages, max_item_bytes=1000)
    assert found[0].kind == "too_large"
    assert found[0].revision == "too_large"
    assert found[0].content is None
    assert counts == {"too_large": 1}


async def test_too_large_at_the_bound_is_an_item() -> None:
    found, _ = await outcomes_of({SEED: text("x" * 1000)}, max_item_bytes=1000)
    assert found[0].kind == "item"


async def test_refused() -> None:
    page = f"{SHUT}/page"
    w = web({page: html()}, {"seeds": [{"url": page}], "include": [{"host": "shut.test"}]})
    crawl = w.crawl()
    await crawl.start()
    outcome = await crawl.step()
    assert outcome is not None
    assert outcome.kind == "refused"
    assert crawl.report().counts == {"fetch_refused": 1}


async def test_a_redirect_to_a_refused_address_is_a_redirect() -> None:
    """M12-48; ``test_refused_redirect`` has every reason."""
    outcome, counts = await first(redirect("http://site.test/plain"))
    assert outcome.kind == "redirected"
    assert counts == {"redirected": 1, "fetch_refused": 1}


@pytest.mark.parametrize("code", [500, 502, 418, 304, 400])
async def test_failed_statuses(code: int) -> None:
    outcome, counts = await first(status(code))
    assert outcome.kind == "failed"
    assert counts == {"fetch_failed": 1}


async def test_429_after_the_retries_is_failed() -> None:
    w = web({SEED: status(429, (("Retry-After", "1"),))}, {"seeds": [{"url": SEED}]})
    crawl = w.crawl()
    await crawl.start()
    outcome = await crawl.step()
    assert outcome is not None
    assert outcome.kind == "failed"
    assert w.asked().count(SEED) == MAX_ATTEMPTS


async def test_fetch_failed() -> None:
    w = web({f"{SITE}/robots.txt": ROBOTS_OPEN}, {"seeds": [{"url": SEED}]})
    crawl = w.crawl()
    await crawl.start()
    outcome = await crawl.step()
    assert outcome is not None
    assert outcome.kind == "failed"
    assert crawl.report().counts == {"fetch_failed": 1}
    assert crawl.report().transient is True


async def test_unavailable() -> None:
    outcome, counts = await first(status(503, (("Retry-After", "100000"),)))
    assert outcome.kind == "unavailable"
    assert counts == {"host_unavailable": 1}


def test_the_tables() -> None:
    assert set(REASON_OF) == set(OUTCOMES)
    assert {"duplicate", "noindex", "redirected", "gone", "denied"} == DELETIONS
    assert {"noindex", "redirected", "gone"} == GONE
    assert {"item", "duplicate"} == READABLE
    assert page_policy.TOO_LARGE == "too_large"
    assert {reason for reason in REASON_OF.values() if reason} <= set(page_policy.PAGE_REASONS)


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        (200, None),
        (204, None),
        (299, None),
        (404, "gone"),
        (410, "gone"),
        (401, "denied"),
        (403, "denied"),
        (300, "failed"),
        (304, "failed"),
        (429, "failed"),
        (500, "failed"),
        (503, "failed"),
        (400, "failed"),
        (199, "failed"),
    ],
)
def test_status_outcome(code: int, kind: str | None) -> None:
    assert status_outcome(code) == kind


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (("noindex",), (True, False)),
        (("brain: noindex",), (True, False)),
        (("Brain: NoIndex",), (True, False)),
        (("other: noindex",), (False, False)),
        (("other: noindex", "nofollow"), (False, True)),
        (("nofollow", "noindex"), (True, True)),
        (("none",), (True, True)),
        (("other: none, brain: nofollow",), (False, True)),
        (("brain: noindex, other: nofollow",), (True, False)),
        (("unavailable_after: 25 Jun 2010 15:00:00 PST, noindex",), (True, False)),
        (("max-snippet: 20",), (False, False)),
        ((), (False, False)),
    ],
)
def test_header_flags(values: tuple[str, ...], expected: tuple[bool, bool]) -> None:
    assert header_flags(values, "brain") == expected


def test_header_directives_scope() -> None:
    assert header_directives(("a, other: b, c, brain: d, e",), "brain") == ["a", "d", "e"]


def test_errors_have_fixed_text() -> None:
    assert str(page_policy.CrawlIncomplete()) == "the crawl pass could not see the whole site"
    assert str(page_policy.PageUnavailable()) == "the page is not available now"
    assert isinstance(page_policy.CrawlIncomplete(), connector_api.ConnectorError)
    assert isinstance(page_policy.PageUnavailable(), connector_api.ConnectorError)


def test_an_outcome_is_checked() -> None:
    from brain.connectors.web.url_policy import WebUrl, normalise

    url = normalise(SEED)
    assert isinstance(url, WebUrl)
    with pytest.raises(connector_api.InvalidValue):
        PageOutcome(url, 0, "other", START)
    with pytest.raises(connector_api.InvalidValue):
        PageOutcome(url, 0, "item", START.replace(tzinfo=None))
