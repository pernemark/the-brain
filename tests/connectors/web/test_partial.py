"""M04-22 criteria 1 to 4: ``discover`` and ``changes`` report a pass that did not see the whole
site as ``partial``. Synthetic pages under ``.test`` on the replay transport; no service.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from brain.connectors.web import budget_calc, html_policy
from brain.connectors.web.budget_calc import charge
from brain.connectors.web.checkpoint_policy import checkpoint_of
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api

from .crawl_support import SITE, Web, drain, html, status, text, web

pytestmark = pytest.mark.anyio

ROOT = f"{SITE}/"


def flat_site(**config: object) -> Web:
    """``/`` links ``/a`` and ``/b``; ``/a`` links ``/deep``."""
    pages = {
        ROOT: html("/a", "/b", title="Home"),
        f"{SITE}/a": html("/deep", title="A"),
        f"{SITE}/b": html(title="B"),
        f"{SITE}/deep": html(title="Deep"),
    }
    return web(pages, dict(config))


def page_cut(_: pytest.MonkeyPatch) -> Web:
    return flat_site(max_pages=2)


def depth_cut(_: pytest.MonkeyPatch) -> Web:
    return flat_site(max_depth=1)


def url_budget_cut(monkeypatch: pytest.MonkeyPatch) -> Web:
    seed, linked = normalise(ROOT), normalise(f"{SITE}/a")
    assert isinstance(seed, WebUrl)
    assert isinstance(linked, WebUrl)
    monkeypatch.setattr(budget_calc, "CRAWL_URL_BYTES", charge(seed) + charge(linked))
    return flat_site()


def over_the_item_limit(_: pytest.MonkeyPatch) -> Web:
    pages = {ROOT: html("/big", title="Home"), f"{SITE}/big": html(body="x" * 4000)}
    return web(pages, max_item_bytes=2000)


def truncated_links(monkeypatch: pytest.MonkeyPatch) -> Web:
    monkeypatch.setattr(html_policy, "MAX_LINKS_PER_PAGE", 1)
    return flat_site()


def unreadable_sitemap(_: pytest.MonkeyPatch) -> Web:
    pages = {
        ROOT: html(title="Home"),
        f"{SITE}/robots.txt": text(f"User-agent: *\nAllow: /\nSitemap: {SITE}/s.xml\n"),
        f"{SITE}/s.xml": text("<urlset><url>", content_type="application/xml"),
    }
    return web(pages)


def whole(_: pytest.MonkeyPatch) -> Web:
    return flat_site()


def whole_with_answers_that_do_not_count(_: pytest.MonkeyPatch) -> Web:
    """A 404, a denied page, a link out of scope and a page robots.txt disallows."""
    pages = {
        ROOT: html("/gone", "/locked", "https://far.test/x", "/private/p", "/a", title="Home"),
        f"{SITE}/robots.txt": text("User-agent: *\nDisallow: /private/\n"),
        f"{SITE}/gone": status(404),
        f"{SITE}/locked": status(403),
        f"{SITE}/a": html(title="A"),
    }
    return web(pages)


Build = Callable[[pytest.MonkeyPatch], Web]
CASES: list[tuple[Build, bool]] = [
    (page_cut, True),
    (depth_cut, True),
    (url_budget_cut, True),
    (over_the_item_limit, True),
    (truncated_links, True),
    (unreadable_sitemap, True),
    (whole, False),
    (whole_with_answers_that_do_not_count, False),
]
IDS = [build.__name__ for build, _ in CASES]


@pytest.mark.parametrize(("build", "partial"), CASES, ids=IDS)
async def test_discover(build: Build, partial: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    w = build(monkeypatch)
    discovery = await w.connector().discover(w.source)
    assert discovery.partial is partial


@pytest.mark.parametrize("batch_pages", [1, 50])
@pytest.mark.parametrize(("build", "partial"), CASES, ids=IDS)
async def test_changes(
    build: Build, partial: bool, batch_pages: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = build(monkeypatch)
    config = dict(built.source.config) | {"batch_pages": batch_pages}
    source = connector_api.Source(
        built.source.id,
        "web",
        config,
        built.source.secrets,
        limits=built.source.limits,
        fetcher=built.source.fetcher,
    )
    batches, _ = await drain(built.connector(), source)
    assert any(batch.partial for batch in batches) is partial
    assert batches[-1].partial is partial
    if not partial:
        assert not any(batch.partial for batch in batches)


async def test_a_page_that_failed_in_the_first_batch_and_recovered_before_the_replay() -> None:
    """Decision 1: the fresh instance's replay reads the page whole and never reports it, so only
    the first batch can carry the failure."""
    pages = {ROOT: html("/flaky", "/a", "/b", "/c", title="Home"), f"{SITE}/flaky": status(503)}
    pages |= {f"{SITE}/{name}": html(title=name) for name in "abc"}
    w = web(pages, {"batch_pages": 3})
    first = await w.connector().changes(w.source, None)
    assert first.partial is True
    w.transport.pages[f"{SITE}/flaky"] = html(title="Flaky")
    rest, _ = await drain(w.connector(), w.source, first.next_checkpoint.value)
    assert not any(batch.partial for batch in rest)
    reported = [c.external_id for batch in (first, *rest) for c in batch.changes]
    assert f"{SITE}/flaky" not in reported


@pytest.mark.parametrize(("config", "partial"), [({"max_pages": 2}, True), ({}, False)])
async def test_a_checkpoint_past_the_end_has_the_replayed_passes_flag(
    config: dict[str, object], partial: bool
) -> None:
    w = flat_site(**config)
    batch = await w.connector().changes(w.source, checkpoint_of(1, 100))
    assert batch.complete is True
    assert list(batch.changes) == []
    assert batch.partial is partial
