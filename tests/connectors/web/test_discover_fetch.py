"""Criterion 9 of M04-4: ``WebConnector.discover`` and ``WebConnector.fetch``.

Every host is under ``.test`` and every page is synthetic.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from brain.connectors.web import identity_policy
from brain.connectors.web.budget_calc import MAX_LISTED_UNCRAWLED
from brain.connectors.web.page_policy import CrawlIncomplete, PageUnavailable
from brain.connectors.web.polite_fetch import HostUnavailable
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api

from .crawl_support import (
    ROBOTS_OPEN,
    SHUT,
    SITE,
    Page,
    Web,
    drain,
    html,
    redirect,
    status,
    text,
    web,
)
from .site_support import START

pytestmark = pytest.mark.anyio

OTHER = "https://other.test"


def url(raw: str) -> WebUrl:
    parsed = normalise(raw)
    assert isinstance(parsed, WebUrl)
    return parsed


def every_outcome() -> dict[str, Page]:
    body = html(title="Dup")
    return {
        f"{SITE}/robots.txt": text("User-agent: *\nDisallow: /private/\n"),
        f"{SITE}/": html(
            "/item",
            "/dup1",
            "/dup2",
            "/noindex",
            "/moved",
            "/gone",
            "/denied",
            "/big",
            "/refused",
            "/private/x",
            f"{OTHER}/o",
            f"{SHUT}/s",
            title="Home",
        ),
        f"{SITE}/item": html(title="Item"),
        f"{SITE}/dup1": body,
        f"{SITE}/dup2": Page(body.status, body.headers, body.body),
        f"{SITE}/noindex": html(head='<meta name="robots" content="noindex">'),
        f"{SITE}/moved": redirect("/item"),
        f"{SITE}/gone": status(410),
        f"{SITE}/denied": status(403),
        f"{SITE}/big": text("x" * 3000),
        f"{SITE}/refused": redirect("http://site.test/plain"),
        f"{OTHER}/o": html(title="Other"),
        f"{SHUT}/s": html(title="Shut"),
    }


def every_site(**config: object) -> Web:
    scope = {"include": [{"host": "site.test"}, {"host": "other.test"}, {"host": "shut.test"}]}
    return web(every_outcome(), scope | dict(config), max_item_bytes=2000)


def ref(raw: str, revision: str | None = None) -> connector_api.ItemRef:
    return connector_api.ItemRef(raw, identity_policy.item_path(url(raw)), revision)


async def test_discover_lists_by_the_outcome_table() -> None:
    w = every_site()
    discovery = await w.connector().discover(w.source)
    listed = [
        (i.ref.external_id, i.status, i.reason, i.ref.source_revision) for i in discovery.items
    ]
    revision = identity_policy.revision_of
    pages = w.transport.pages
    assert listed == [
        (f"{SITE}/", "available", None, revision(pages[f"{SITE}/"].body)),
        (f"{SITE}/item", "available", None, revision(pages[f"{SITE}/item"].body)),
        (f"{SITE}/dup1", "available", None, revision(pages[f"{SITE}/dup1"].body)),
        (f"{SITE}/big", "skipped", "too_large", "too_large"),
        (f"{OTHER}/o", "available", None, revision(pages[f"{OTHER}/o"].body)),
        (f"{SHUT}/s", "skipped", "fetch_refused", None),
    ]
    assert [(c.external_id, c.name) for c in discovery.collections] == [
        (SITE, SITE),
        (OTHER, OTHER),
        (SHUT, SHUT),
    ]
    for item in discovery.items:
        assert item.collection_id == identity_policy.collection_of(url(item.ref.external_id))[0]
        assert item.ref.path == identity_policy.item_path(url(item.ref.external_id))


async def test_discover_holds_no_body() -> None:
    w = every_site()
    connector = w.connector()
    discovery = await connector.discover(w.source)
    w.reset_requests()
    item = discovery.items[1]
    await connector.fetch(w.source, item.ref)
    assert w.asked() == [item.ref.external_id]


async def test_discover_raises_on_one_failing_page() -> None:
    pages = every_outcome() | {f"{SITE}/item": status(503)}
    w = web(pages, {"include": [{"host": "site.test"}, {"host": "other.test"}]})
    with pytest.raises(CrawlIncomplete) as caught:
        await w.connector().discover(w.source)
    assert str(caught.value) == "the crawl pass could not see the whole site"


async def test_discover_raises_on_an_unreachable_robots_txt() -> None:
    pages = every_outcome() | {f"{OTHER}/robots.txt": status(503)}
    w = web(pages, {"include": [{"host": "site.test"}, {"host": "other.test"}]})
    with pytest.raises(CrawlIncomplete):
        await w.connector().discover(w.source)


async def test_discover_raises_on_a_host_given_up() -> None:
    pages = every_outcome() | {f"{OTHER}/o": status(503, (("Retry-After", "100000"),))}
    w = web(pages, {"include": [{"host": "site.test"}, {"host": "other.test"}]})
    with pytest.raises(CrawlIncomplete):
        await w.connector().discover(w.source)


def wide(count: int) -> dict[str, Page]:
    return {f"{SITE}/": html(*[f"/w{n}" for n in range(count)])} | {
        f"{SITE}/w{n}": html(title=str(n)) for n in range(count)
    }


@pytest.mark.parametrize("cut", [MAX_LISTED_UNCRAWLED, MAX_LISTED_UNCRAWLED + 1])
async def test_discover_returns_on_a_page_cut_and_lists_the_uncrawled(cut: int) -> None:
    crawled = 3
    w = web(wide(crawled - 1 + cut), {"max_pages": crawled})
    discovery = await w.connector().discover(w.source)
    available = [i for i in discovery.items if i.status == "available"]
    skipped = [i for i in discovery.items if i.status == "skipped"]
    assert len(available) == crawled
    assert len(skipped) == MAX_LISTED_UNCRAWLED
    assert all(i.reason == "page_limit" and i.ref.source_revision is None for i in skipped)
    assert skipped[0].ref.external_id == f"{SITE}/w{crawled - 1}"
    ids = [i.ref.external_id for i in discovery.items]
    assert len(ids) == len(set(ids))
    if cut > MAX_LISTED_UNCRAWLED:
        assert f"{SITE}/w{crawled - 1 + MAX_LISTED_UNCRAWLED}" not in ids


async def test_discover_lists_a_depth_cut() -> None:
    pages = {f"{SITE}/": html("/a"), f"{SITE}/a": html("/b"), f"{SITE}/b": html()}
    w = web(pages, {"max_depth": 1})
    discovery = await w.connector().discover(w.source)
    assert [(i.ref.external_id, i.status, i.reason) for i in discovery.items] == [
        (f"{SITE}/", "available", None),
        (f"{SITE}/a", "available", None),
        (f"{SITE}/b", "skipped", "too_deep"),
    ]


async def test_an_item_is_never_relisted_as_uncrawled() -> None:
    pages = {
        f"{SITE}/": html("/a", "/b", "/c"),
        f"{SITE}/a": html("/"),
        f"{SITE}/b": html("/a"),
        f"{SITE}/c": html(),
    }
    w = web(pages, {"max_pages": 2})
    discovery = await w.connector().discover(w.source)
    ids = [i.ref.external_id for i in discovery.items]
    assert ids == [f"{SITE}/", f"{SITE}/a", f"{SITE}/b", f"{SITE}/c"]


async def test_trap_and_robots_refusals_are_not_listed() -> None:
    pages = {
        f"{SITE}/robots.txt": text("User-agent: *\nDisallow: /private/\n"),
        f"{SITE}/": html("/private/a", "https://far.test/x", "/a/a/a/a/a/a/a/a/a/a/a/a/a/a"),
    }
    w = web(pages)
    discovery = await w.connector().discover(w.source)
    assert [i.ref.external_id for i in discovery.items] == [f"{SITE}/"]


async def test_fetch_from_a_held_body_makes_no_request() -> None:
    w = every_site()
    connector = w.connector()
    batch = await connector.changes(w.source, None)
    change = next(c for c in batch.changes if c.external_id == f"{SITE}/item")
    w.reset_requests()
    item = await connector.fetch(w.source, ref(change.external_id, change.source_revision))
    assert w.asked() == []
    assert item.content == w.transport.pages[f"{SITE}/item"].body
    assert item.title == "Item"
    assert item.fetched_at == START
    again = await connector.fetch(w.source, ref(change.external_id, change.source_revision))
    assert w.asked() == [f"{SITE}/item"]
    assert again.content == item.content


async def test_fetch_after_a_miss_requests_once() -> None:
    w = every_site()
    connector = w.connector()
    item = await connector.fetch(w.source, ref(f"{SITE}/item", "sha256:" + "0" * 64))
    assert w.asked() == [f"{SITE}/robots.txt", f"{SITE}/item"]
    assert item.source_revision == identity_policy.revision_of(
        w.transport.pages[f"{SITE}/item"].body
    )


async def test_a_held_body_with_another_revision_is_not_used() -> None:
    w = every_site()
    connector = w.connector()
    batch = await connector.changes(w.source, None)
    change = next(c for c in batch.changes if c.external_id == f"{SITE}/item")
    w.transport.pages[f"{SITE}/item"] = html(title="Changed")
    w.reset_requests()
    item = await connector.fetch(w.source, ref(change.external_id, "sha256:" + "1" * 64))
    assert w.asked() == [f"{SITE}/item"]
    assert item.title == "Changed"


async def test_the_fetched_item() -> None:
    w = every_site()
    item = await w.connector().fetch(w.source, ref(f"{SITE}/item"))
    body = w.transport.pages[f"{SITE}/item"].body
    revision = identity_policy.revision_of(body)
    assert item.ref == connector_api.ItemRef(f"{SITE}/item", "site.test/item", revision)
    assert item.source_revision == revision
    assert item.content == body
    assert item.media_type == "text/html"
    assert item.title == "Item"
    assert item.path == "site.test/item"
    assert item.canonical_url == f"{SITE}/item"
    assert item.owner is None
    assert type(item.fetched_at) is datetime
    assert item.fetched_at.utcoffset() is not None


async def test_the_title_falls_back_to_the_canonical_link() -> None:
    pages = {f"{SITE}/robots.txt": ROBOTS_OPEN, f"{SITE}/plain": text("no title")}
    w = web(pages)
    item = await w.connector().fetch(w.source, ref(f"{SITE}/plain"))
    assert item.title == f"{SITE}/plain"
    assert item.media_type == "text/plain"


async def test_a_canonical_url_meets_rule_12() -> None:
    pages = {f"{SITE}/robots.txt": ROBOTS_OPEN, f"{SITE}/a%20b?x=1&y=%C3%A9": html(title="Q")}
    w = web(pages)
    item = await w.connector().fetch(w.source, ref(f"{SITE}/a%20b?x=1&y=%C3%A9"))
    link = item.canonical_url
    assert link == f"{SITE}/a%20b?x=1&y=%C3%A9"
    assert link.isascii()
    assert link.startswith("https://")
    assert "#" not in link
    assert " " not in link
    assert "@" not in link
    assert connector_api.text_ok(link, connector_api.MAX_URL_BYTES)


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        (f"{SITE}/gone", connector_api.ItemGone),
        (f"{SITE}/moved", connector_api.ItemGone),
        (f"{SITE}/noindex", connector_api.ItemGone),
        (f"{SITE}/denied", connector_api.ItemDenied),
        (f"{SITE}/big", connector_api.ItemTooLarge),
        (f"{SITE}/refused", connector_api.ItemGone),
        (f"{SHUT}/s", PageUnavailable),
        (f"{SITE}/private/x", connector_api.ItemGone),
        ("https://far.test/x", connector_api.ItemGone),
    ],
)
async def test_fetch_rows(raw: str, error: type[Exception]) -> None:
    w = every_site()
    with pytest.raises(error):
        await w.connector().fetch(w.source, ref(raw))
    assert "https://far.test/x" not in w.asked()
    assert f"{SITE}/private/x" not in w.asked()


async def test_fetch_of_a_duplicate_returns_its_content() -> None:
    w = every_site()
    item = await w.connector().fetch(w.source, ref(f"{SITE}/dup2"))
    assert item.content == w.transport.pages[f"{SITE}/dup2"].body


async def test_fetch_of_a_failed_page() -> None:
    w = web({f"{SITE}/robots.txt": ROBOTS_OPEN, f"{SITE}/x": status(500)})
    with pytest.raises(PageUnavailable) as caught:
        await w.connector().fetch(w.source, ref(f"{SITE}/x"))
    assert str(caught.value) == "the page is not available now"


async def test_fetch_on_a_host_given_up_raises_host_unavailable() -> None:
    w = web(
        {f"{SITE}/robots.txt": ROBOTS_OPEN, f"{SITE}/x": status(503, (("Retry-After", "100000"),))}
    )
    with pytest.raises(HostUnavailable):
        await w.connector().fetch(w.source, ref(f"{SITE}/x"))


@pytest.mark.parametrize("robots", [status(503), status(500)])
async def test_fetch_with_an_unreachable_robots_txt(robots: Page) -> None:
    w = web({f"{SITE}/robots.txt": robots, f"{SITE}/x": html()})
    with pytest.raises(PageUnavailable):
        await w.connector().fetch(w.source, ref(f"{SITE}/x"))
    assert f"{SITE}/x" not in w.asked()


@pytest.mark.parametrize(
    "raw",
    [
        "HTTPS://Site.test/",
        f"{SITE}/a/../b",
        f"{SITE}/x#frag",
        f"{SITE}",
        "site.test/x",
        f"{SITE}/%7e",
        "not a url",
        "",
    ],
)
async def test_fetch_on_an_id_not_in_normal_form(raw: str) -> None:
    w = every_site()
    try:
        item_ref = connector_api.ItemRef(raw, "site.test/x", None)
    except connector_api.InvalidValue:
        return
    with pytest.raises(connector_api.ItemGone):
        await w.connector().fetch(w.source, item_ref)
    assert w.asked() == []


async def test_discover_then_changes_on_one_instance() -> None:
    w = every_site()
    connector = w.connector()
    await connector.discover(w.source)
    batches, _ = await drain(connector, w.source)
    assert sum(len(b.changes) for b in batches) > 0
