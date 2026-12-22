"""M04-5 carry-over fixtures: five site shapes and the id stability of decision 8, read through
``WebConnector.discover`` on the replay transport (every host is under ``.test``, every page is
synthetic).

Crawl-level ``scope_incomplete`` coverage is a follow-up (the work file); here a budget cut shows
as ``skipped`` ``url_budget`` listings, never as an ``available`` item.
"""

from __future__ import annotations

import pytest

from brain.connectors.web import budget_calc
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api

from .crawl_support import SITE, Page, Web, html, redirect, web

pytestmark = pytest.mark.anyio

FAR = "https://far.test"


def url(raw: str) -> WebUrl:
    parsed = normalise(raw)
    assert isinstance(parsed, WebUrl)
    return parsed


def available(discovery: connector_api.Discovery) -> list[str]:
    return [i.ref.external_id for i in discovery.items if i.status == "available"]


def skipped(discovery: connector_api.Discovery) -> list[tuple[str, str | None]]:
    return [(i.ref.external_id, i.reason) for i in discovery.items if i.status == "skipped"]


async def listing(w: Web) -> connector_api.Discovery:
    return await w.connector().discover(w.source)


async def test_a_link_loop_ends_and_lists_each_page_once() -> None:
    w = web(
        {
            f"{SITE}/": html("/a", title="Home"),
            f"{SITE}/a": html("/b", "/", title="A"),
            f"{SITE}/b": html("/a", "/b", "/", title="B"),
        }
    )
    found = available(await listing(w))
    assert found == [f"{SITE}/", f"{SITE}/a", f"{SITE}/b"]
    assert len(set(found)) == len(found)
    assert all(w.asked().count(u) == 1 for u in found if u != f"{SITE}/")  # none fetched twice


async def test_a_redirect_to_an_admitted_page_lists_only_the_target() -> None:
    w = web(
        {
            f"{SITE}/": html("/old", "/new", title="Home"),
            f"{SITE}/old": redirect("/new"),
            f"{SITE}/new": html(title="New"),
        }
    )
    discovery = await listing(w)
    assert available(discovery) == [f"{SITE}/", f"{SITE}/new"]
    assert f"{SITE}/old" not in [i.ref.external_id for i in discovery.items]


async def test_a_duplicate_body_lists_the_first_crawled_copy_only() -> None:
    same = html(title="Same", body="<p>identical</p>")
    w = web(
        {
            f"{SITE}/": html("/one", "/two", title="Home"),
            f"{SITE}/one": same,
            f"{SITE}/two": Page(same.status, same.headers, same.body),
        }
    )
    discovery = await listing(w)
    assert available(discovery) == [f"{SITE}/", f"{SITE}/one"]
    assert f"{SITE}/two" not in [i.ref.external_id for i in discovery.items]


async def test_a_redirect_out_of_scope_is_skipped_and_never_listed_available() -> None:
    w = web(
        {
            f"{SITE}/": html("/leaves", title="Home"),
            f"{SITE}/leaves": redirect(f"{FAR}/landing"),
            f"{FAR}/landing": html(title="Far"),
        }
    )
    discovery = await listing(w)
    assert available(discovery) == [f"{SITE}/"]
    assert all(not i.ref.external_id.startswith(FAR) for i in discovery.items)


async def test_a_budget_cut_skips_the_rest_with_url_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    links = [f"/p{n:03d}" for n in range(8)]
    pages = {f"{SITE}/": html(*links, title="Home")} | {SITE + p: html(title=p) for p in links}
    w = web(pages, {"max_pages": 1000})
    room = budget_calc.charge(url(f"{SITE}/")) + 3 * budget_calc.charge(url(f"{SITE}{links[0]}"))
    monkeypatch.setattr(budget_calc, "CRAWL_URL_BYTES", room)
    discovery = await listing(w)
    assert available(discovery) == [f"{SITE}/", *(SITE + p for p in links[:3])]
    assert skipped(discovery) == [(SITE + p, "url_budget") for p in links[3:]]
    assert all(i.ref.source_revision is None for i in discovery.items if i.status == "skipped")


def reordered(order: list[str]) -> Web:
    """The same eight pages, linked from the home page in ``order``."""
    pages = {f"{SITE}/": html(*order, title="Home")}
    pages |= {f"{SITE}/{n}": html(title=n.upper(), body=f"<p>page {n}</p>") for n in order}
    return web(pages)


async def test_ids_do_not_depend_on_crawl_order() -> None:
    names = [f"n{k}" for k in range(8)]
    first = await listing(reordered(names))
    second = await listing(reordered(list(reversed(names))))
    assert available(first) != available(second)  # the crawl orders differ
    home = f"{SITE}/"  # its body (the link list) follows the link order; its id does not

    def by_id(d: connector_api.Discovery) -> dict[str, tuple[str | None, str | None]]:
        return {
            i.ref.external_id: (i.ref.path, i.ref.source_revision)
            for i in d.items
            if i.ref.external_id != home
        }

    ids_first, ids_second = by_id(first), by_id(second)
    assert {i.ref.external_id for i in first.items} == {i.ref.external_id for i in second.items}
    assert ids_first == ids_second
