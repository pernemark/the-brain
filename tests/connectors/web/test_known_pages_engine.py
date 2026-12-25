"""M12-53 through the engine: what a reconcile leaves of a site that no pass sees whole.

The real ``sync`` and ``reconcile`` handlers on real PostgreSQL; the replay site and the fake clock
of ``known_support``. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.web import frontier_calc, identity_policy, site_rules
from brain.connectors.web.known_pages import KnownPages
from brain.connectors.web.page_policy import CrawlIncomplete
from brain.core import connector_api
from brain.core.catalog import known as known_reads

from .crawl_support import HTML, SITE, Page, html, redirect, status, text
from .known_support import BOTH, OTHER, Start, sitemap

pytestmark = pytest.mark.anyio

MAPS = {"sitemaps": [{"url": f"{SITE}/sitemap.xml"}]}


def tree() -> dict[str, Page]:
    """``/`` links ``/a`` and ``/b``, ``/a`` links ``/a1``, ``/a1`` links ``/a2``; ``/only`` stands
    in the sitemap alone."""
    return {
        "/": html("/a", "/b", title="Home"),
        "/a": html("/a1", title="A"),
        "/b": html(title="B"),
        "/a1": html("/a2", title="A1"),
        "/a2": html(title="A2"),
        "/only": html(title="Only"),
        "/sitemap.xml": sitemap("/only"),
    }


ALL = {"/", "/a", "/b", "/a1", "/a2", "/only"}
CUTS: dict[str, tuple[dict[str, Any], dict[str, Page]]] = {
    "max_pages": ({"max_pages": 3}, {}),
    "max_depth": ({"max_depth": 1}, {}),
    "sitemap 503": ({}, {"/sitemap.xml": status(503)}),
    "sitemap 404": ({}, {"/sitemap.xml": status(404)}),
}


@pytest.mark.parametrize("cut", CUTS)
async def test_a_page_that_a_cut_pass_did_not_reach_stays(start: Start, cut: str) -> None:
    """Criterion 1."""
    config, changed = CUTS[cut]
    async with start(tree(), MAPS) as e:
        await e.sync()
        assert await e.live() == await e.shown() == ALL
        await e.configure(**config)
        e.put(changed)
        await e.sync()
        before = e.env.clock()
        log = await e.change_log()
        await e.reconcile()
        assert await e.live() == ALL
        assert await e.read_since(before) == ALL
        assert await e.shown() == ALL
        before = e.env.clock()
        await e.reconcile()
        assert await e.change_log() == log
        assert await e.shown() == ALL == await e.read_since(before)


@pytest.mark.parametrize("code", [500, 503])
async def test_a_sitemap_whose_origin_has_no_readable_robots_txt(start: Start, code: int) -> None:
    """Criterion 1: ``/far`` stands only in the sitemap of another host."""
    pages = {"/": html("/a", "/b"), "/a": html(title="A"), "/b": html(title="B")}
    pages |= {"/far": html(title="Far"), f"{OTHER}/map.xml": sitemap("/far")}
    config = {"include": BOTH, "sitemaps": [{"url": f"{OTHER}/map.xml"}]}
    async with start(pages, config) as e:
        await e.sync()
        assert await e.shown() == {"/", "/a", "/b", "/far"}
        e.put({f"{OTHER}/robots.txt": status(code), "/b": status(404)})
        await e.reconcile()
        assert await e.live() == await e.shown() == {"/", "/a", "/far"}


SHUT = '<meta name="robots" content="noindex">'
FAILED_PASS: dict[str, dict[str, Page]] = {
    "a page at 503": {"/a": status(503)},
    "a host given up": {"/a": status(503, (("Retry-After", "301"),))},
    "no robots.txt": {"/robots.txt": status(500)},
}


@pytest.mark.parametrize("case", FAILED_PASS)
async def test_a_pass_that_a_failure_cut_deletes_nothing(start: Start, case: str) -> None:
    """Criterion 3: ``/b`` is gone and the pass is cut as well; nothing is deleted."""
    async with start(tree(), MAPS) as e:
        await e.sync()
        e.put(FAILED_PASS[case] | {"/b": status(404)})
        await e.configure(max_depth=1)
        e.asked_by()
        with pytest.raises(CrawlIncomplete):
            await e.reconcile()
        assert not {"/a1", "/a2"} & set(e.asked_by())
        assert await e.live() == ALL


ANSWERS: dict[str, Page] = {
    "404": status(404),
    "410": status(410),
    "401": status(401),
    "403": status(403),
    "meta": html(title="M", head=SHUT),
    "header": Page(200, (("Content-Type", HTML), ("X-Robots-Tag", "noindex")), b"n"),
    "moved": redirect("/target"),
    "away": redirect("https://third.test/x"),
    "big": text("x" * 3000),
    "refused": redirect("http://site.test/plain"),
    "new": html(title="New", body="changed"),
    "same": html(title="same"),
}
KEPT = {"big", "refused", "new", "same"}


async def test_what_a_known_page_answers_counts(start: Start) -> None:
    """Criterion 4: ``/o-*`` were offered to the pass and refused for the depth, ``/n-*`` never
    offered."""
    offered, never = ([f"/{kind}-{name}" for name in ANSWERS] for kind in "on")
    pages = {path: html(title=path) for path in (*offered, *never)}
    pages |= {"/o-same": html(title="same o"), "/n-same": html(title="same n")}
    pages |= {"/": html(*offered, "/hub"), "/hub": html(*never), "/target": html(title="T")}
    pages |= {"https://third.test/x": html(title="X")}
    async with start(pages, max_item_bytes=2000) as e:
        await e.sync()
        assert await e.live() == {"/", "/hub", *offered, *never}
        e.put({"/": html(*offered, "/dup"), "/hub": e.w.transport.pages[f"{SITE}/n-same"]})
        for path in (*offered, *never):
            if not path.endswith("-same"):
                e.put({path: ANSWERS[path[3:]]})
        e.put({"/n-new": html(title="Newer", body="changed too")})
        await e.configure(max_depth=0)
        e.asked_by()
        await e.reconcile()
        kept = {path for path in (*offered, *never) if path[3:] in KEPT}
        # "/hub" now holds what "/n-same" holds, and comes before it.
        assert await e.live() == {"/", "/hub"} | kept - {"/n-same"} | {"/dup"}
        unread = {f"/{kind}-{name}" for kind in "on" for name in ("big", "refused")}
        assert await e.shown() == await e.live() - unread - {"/dup"}
        asked = e.asked_by()
        assert "/target" in asked  # the hop of the redirect alone
        found = await e.assets()
        for path in ("/o-new", "/n-new"):
            assert asked.count(path) == 2  # read, then fetched for its new content
            body = e.w.transport.pages[SITE + path].body
            assert found[path]["revision"] == identity_policy.revision_of(body)
        assert asked.count("/o-same") == 1


async def test_a_page_that_the_rules_refuse_goes(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 5: none of them is asked for; ``/`` links two of them and refuses them for the
    depth first."""
    gone = ["/scope/a", "/shut/a", "/robots/a", "/q?v=3", "/q?v=4", "/x/x/x/x", "/p?b=1&a=2"]
    stay = ["/q?v=1", "/q?v=2", "/p?a=1&b=2"]
    pages = {path: html(title=path) for path in (*gone, *stay)}
    pages["/"] = html(*gone, *stay)
    async with start(pages) as e:
        with monkeypatch.context() as earlier:
            earlier.setattr(frontier_calc, "MAX_SEGMENT_REPEATS", 9)
            await e.sync()
        assert await e.live() == {"/", *gone, *stay}
        e.put({"/": html("/q?v=2", "/q?v=4", "/x/x/x/x", title="Home")})
        e.put({"/robots.txt": text("User-agent: *\nDisallow: /robots/\n")})
        include = [{"host": "site.test", "path_prefix": p} for p in ("/q", "/p", "/x", "/shut")]
        await e.configure(
            seeds=[{"url": f"{SITE}/q?v=1"}],
            include=[*include, {"host": "site.test", "path_prefix": "/robots"}],
            exclude=[{"path_prefix": "/shut/"}],
            max_query_variants=2,
            sort_query=True,
            max_depth=0,
        )
        e.put({"/q?v=1": html("/q?v=2", "/q?v=4", "/x/x/x/x", title="/q?v=1")})
        e.asked_by()
        await e.reconcile()
        assert not {*gone, "/"} & set(e.asked_by())
        assert await e.live() == await e.shown() == set(stay)


async def test_a_page_on_an_origin_over_the_limit_is_kept_and_hidden(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 5."""
    away = f"{OTHER}/a"
    pages = {"/": html(away, "/a"), "/a": html(title="A"), away: html(title="Other")}
    async with start(pages, {"include": BOTH}) as e:
        await e.sync()
        assert await e.shown() == {"/", "/a", away}
        e.put({"/": html("/a", title="Home")})
        await e.configure(max_depth=0)
        monkeypatch.setattr(site_rules, "MAX_ORIGINS", 1)
        e.asked_by()
        await e.reconcile()
        assert e.asked_by() == ["/", "/a", "/"]  # "/" is new, so it is fetched too
        assert await e.live() == {"/", "/a", away}
        assert await e.shown() == {"/", "/a"}


async def test_a_page_that_lost_its_last_link(start: Start) -> None:
    """Criterion 7."""
    async with start({"/": html("/a", "/b"), "/a": html(title="A"), "/b": html(title="B")}) as e:
        await e.sync()
        e.put({"/": html("/a", title="Home")})
        await e.configure(max_depth=0)
        await e.reconcile()
        assert await e.shown() == {"/", "/a", "/b"}  # it answers, and no pass saw the whole site
        await e.configure(max_depth=5)
        await e.reconcile()
        assert await e.live() == {"/", "/a"}


@pytest.mark.parametrize(
    "parent", [status(404), status(403), html(head=SHUT), redirect("/b")], ids=lambda p: p.status
)
async def test_the_child_of_a_page_that_is_gone_goes(start: Start, parent: Page) -> None:
    """Criterion 7: the pass saw what the parent answers, so it is complete."""
    pages = {"/": html("/a", "/b"), "/a": html("/child"), "/b": html(title="B")}
    async with start(pages | {"/child": html(title="Child")}) as e:
        await e.sync()
        assert await e.live() == {"/", "/a", "/b", "/child"}
        e.put({"/a": parent})
        await e.reconcile()
        assert await e.live() == {"/", "/b"}


@pytest.mark.parametrize("good_reads", [0, 1, 4, 5])
async def test_a_view_that_cannot_answer_deletes_nothing(
    start: Start, monkeypatch: pytest.MonkeyPatch, good_reads: int
) -> None:
    """Criterion 9: also when it fails at its second page. The first four reads are those at the
    start of the pass (M12-68)."""
    whole = known_reads.live_after
    reads = 0

    async def failing(*args: Any) -> Any:
        nonlocal reads
        reads += 1
        if reads > good_reads:
            raise OSError
        return await whole(*args)

    async with start(tree(), MAPS) as e:
        await e.sync()
        e.put({"/b": status(404)})
        await e.configure(max_depth=0)
        monkeypatch.setattr(known_reads, "live_after", failing)
        monkeypatch.setattr(connector_api, "MAX_KNOWN_PAGE", 2)
        e.asked_by()
        with pytest.raises(connector_api.KnownItemsUnavailable):
            await e.reconcile()
        assert not {"/b", "/a1", "/a2"} & set(e.asked_by())
        assert await e.live() == ALL


async def test_what_was_deleted_before_comes_back(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 11: the first reconcile asks for no known page, as before M12-53."""

    async def nothing(*args: object) -> None:
        return None

    async with start(tree(), MAPS) as e:
        await e.sync()
        whole = await e.assets()
        await e.configure(max_depth=1)
        with monkeypatch.context() as earlier:
            earlier.setattr(KnownPages, "run", nothing)
            await e.reconcile()
        assert await e.live() == ALL - {"/a2"}
        await e.configure(max_depth=5)
        await e.sync()
        back = (await e.assets())["/a2"]
        assert (back["id"], back["revision"]) == (whole["/a2"]["id"], whole["/a2"]["revision"])
        assert await e.shown() == ALL
        await e.configure(max_depth=1)
        await e.reconcile()
        assert await e.shown() == ALL
