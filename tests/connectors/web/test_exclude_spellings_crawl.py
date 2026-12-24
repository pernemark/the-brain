"""M12-55 criteria 3 and 7: every way an address comes into a pass, on the replay fetcher.

``/private/`` is excluded. The site answers its spellings with a page of their own, as a server
that merges slashes or decodes ``%2F`` does. Every host is under ``.test``.
"""

from __future__ import annotations

import pytest

from brain.connectors.web.config_policy import WebConfigError
from brain.connectors.web.connector_config_policy import parse_web_config
from brain.core import connector_api

from .crawl_support import SITE, Page, Web, drain, html, redirect, status, text, web
from .site_support import index, urlset

pytestmark = pytest.mark.anyio

SHUT = {"exclude": [{"path_prefix": "/private/"}]}
SPELLINGS = ["//private/a", "/x/..%2Fprivate/a"]
OPEN = {f"{SITE}/open": html(title="Open")}


def xml(body: str) -> Page:
    return Page(200, (("Content-Type", "application/xml"),), body.encode())


def ways(path: str) -> dict[str, dict[str, Page]]:
    """Way in: the pages that name ``path``. The page itself is added by ``site``."""
    base, name = path.rsplit("/", 1)
    target = f"{SITE}{path}"
    robots = f"User-agent: *\nAllow: /\nSitemap: {SITE}/map.xml\n"
    return {
        "a link in full": {f"{SITE}/": html(target, "/open")},
        "a relative link": {f"{SITE}/": html(f"/.{path}", "/open")},
        "base": {f"{SITE}/": html(name, "/open", head=f'<base href="/.{base}/">')},
        "a sitemap entry": {
            f"{SITE}/": html("/open"),
            f"{SITE}/robots.txt": text(robots),
            f"{SITE}/map.xml": xml(urlset(target)),
        },
    }


def site(pages: dict[str, Page], path: str, excluded: bool) -> Web:
    served = OPEN | {f"{SITE}{path}": html(title="Shut", body="shut")} | pages
    return web(served, SHUT if excluded else {})


async def found_by(w: Web) -> set[str]:
    """The items of a sync and of a reconcile, which agree."""
    batches, _ = await drain(w.connector(), w.source)
    changed = {c.external_id for b in batches for c in b.changes if c.kind != "deleted"}
    listed = await w.connector().discover(w.source)
    assert {item.ref.external_id for item in listed.items} == changed
    return changed


@pytest.mark.parametrize("path", SPELLINGS)
@pytest.mark.parametrize("way", ways("/a/b"))
async def test_an_excluded_spelling_does_not_come_in(way: str, path: str) -> None:
    target = f"{SITE}{path}"
    control = site(ways(path)[way], path, excluded=False)
    assert await found_by(control) == {f"{SITE}/", f"{SITE}/open", target}
    w = site(ways(path)[way], path, excluded=True)
    assert await found_by(w) == {f"{SITE}/", f"{SITE}/open"}
    assert f"{SITE}/open" in w.asked()
    assert target not in w.asked()


@pytest.mark.parametrize("path", SPELLINGS)
@pytest.mark.parametrize("location", ["{site}{path}", "/.{path}"])
async def test_a_redirect_to_an_excluded_spelling_gives_no_item(location: str, path: str) -> None:
    pages = {
        f"{SITE}/": html("/moved", "/open"),
        f"{SITE}/moved": redirect(location.format(site=SITE, path=path)),
    }
    everything = {f"{SITE}/", f"{SITE}/open"}
    assert await found_by(site(pages, path, excluded=False)) == everything | {f"{SITE}{path}"}
    assert await found_by(site(pages, path, excluded=True)) == everything


@pytest.mark.parametrize("path", SPELLINGS)
@pytest.mark.parametrize("named_by", ["robots.txt", "an index"])
async def test_a_sitemap_on_an_excluded_spelling_is_not_read(named_by: str, path: str) -> None:
    target = f"{SITE}{path}"
    first = target if named_by == "robots.txt" else f"{SITE}/index.xml"
    pages = {
        f"{SITE}/": html(),
        f"{SITE}/robots.txt": text(f"User-agent: *\nAllow: /\nSitemap: {first}\n"),
        f"{SITE}/index.xml": xml(index(target)),
        target: xml(urlset(f"{SITE}/open")),
    }
    control = site(pages, path, excluded=False)
    assert await found_by(control) == {f"{SITE}/", f"{SITE}/open"}
    w = site(pages, path, excluded=True)
    assert await found_by(w) == {f"{SITE}/"}
    assert target not in w.asked()


@pytest.mark.parametrize("path", SPELLINGS)
def test_a_configured_sitemap_on_an_excluded_spelling_is_refused(path: str) -> None:
    config = {"seeds": [{"url": f"{SITE}/"}], "sitemaps": [{"url": f"{SITE}{path}"}]}
    assert len(parse_web_config(config).site.sitemaps) == 1
    with pytest.raises(WebConfigError):
        parse_web_config(config | SHUT)


@pytest.mark.parametrize("path", SPELLINGS)
async def test_fetch_and_permissions_of_an_excluded_spelling(path: str) -> None:
    target = f"{SITE}{path}"
    ref = connector_api.ItemRef(target, "site.test/a", None)
    control = site({f"{SITE}/": html()}, path, excluded=False)
    evidence = await control.connector().permissions(control.source, ref)
    assert {p.value for p in evidence.principals} == {"public"}
    w = site({f"{SITE}/": html()}, path, excluded=True)
    with pytest.raises(connector_api.PermissionUnknown):
        await w.connector().permissions(w.source, ref)
    with pytest.raises(connector_api.ItemGone):
        await w.connector().fetch(w.source, ref)
    assert target not in w.asked()


async def test_the_address_is_asked_for_stored_and_cited_as_it_is_written() -> None:
    """Criterion 7: the reading is for the comparison alone."""
    written = f"{SITE}/a//b;v=1/C%2Fd"
    pages = {f"{SITE}/": html(written), written: html(title="W"), f"{SITE}/z": status(404)}
    w = web(pages, {"exclude": [{"path_prefix": "/z/"}]})
    connector = w.connector()
    batches, _ = await drain(connector, w.source)
    changes = {c.external_id: c for b in batches for c in b.changes}
    assert set(changes) == {f"{SITE}/", written}
    ref = connector_api.ItemRef(written, "site.test/a", None)
    item = await connector.fetch(w.source, ref)
    assert item.ref.external_id == written
    assert item.canonical_url == written
    assert {sent.url for sent in w.transport.sent} == {f"{SITE}/", f"{SITE}/robots.txt", written}
