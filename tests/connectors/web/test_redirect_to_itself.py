"""M12-59 criteria 3 and 4: a page that redirects to another spelling of its own address.

A dot segment in the address that was asked for can lead a server elsewhere than its normal form
says: ``/docs//%2e%2e/private/a`` is ``/private/a`` for one that merges slashes first. ``/private/``
is excluded, and the site answers such an address with the page of the excluded area. Synthetic
pages under ``.test`` only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import pytest

from brain.connectors.web import budget_calc, identity_policy
from brain.connectors.web.page_policy import CrawlIncomplete
from brain.core import connector_api

from .crawl_support import SITE, Web, drain, html, redirect, status, web
from .known_support import BOTH, OTHER, Engine, Start, addressed

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-WORDS"
SHUT = html(title=CANARY, body=CANARY)
RULE = {"exclude": [{"path_prefix": "/private/"}]}
# The page, and where it redirects to: the normal form of the second is the first.
ELSEWHERE = [
    ("/docs/private/a", "/docs//%2e%2e/private/a"),
    ("/docs/private/a", "/docs/x/%2E%2e/private/a"),
    ("/docs/private/a", "/docs/%2e/private/a"),
    ("/docs//private/a", "/docs//%2e/private/a"),
    ("/docs/", "/docs//%2e%2e"),
    ("/docs/", "/docs/x/.%2e"),
    ("/docs/", "/docs/%2e"),
    ("/docs//", "/docs//%2e"),
]
EACH = pytest.mark.parametrize(("page", "target"), ELSEWHERE)


def site(page: str, target: str, **config: Any) -> Web:
    pages = {"/": html(SITE + page, title="Home"), page: redirect(target), target: SHUT}
    return web(addressed(pages), RULE | config)


def ref(page: str) -> connector_api.ItemRef:
    return connector_api.ItemRef(SITE + page, "site.test/a", None)


async def assert_gone(w: Web, page: str, connector: Any = None) -> None:
    """Neither ``permissions`` nor ``fetch`` takes the answer for the page."""
    connector = connector or w.connector()
    with pytest.raises(connector_api.ItemGone):
        await connector.permissions(w.source, ref(page))
    with pytest.raises(connector_api.ItemGone):
        await connector.fetch(w.source, ref(page))


@EACH
async def test_in_a_pass_it_is_a_redirect(page: str, target: str) -> None:
    w = site(page, target)
    connector = w.connector()
    batches, _ = await drain(connector, w.source)
    changes = {c.external_id: c.kind for batch in batches for c in batch.changes}
    assert changes == {f"{SITE}/": "added", SITE + page: "deleted"}
    assert w.asked().count(SITE + target) == 1  # the hop of the redirect alone
    assert batches[-1].partial is False
    await assert_gone(w, page, connector)
    crawl = w.crawl()
    await crawl.start()
    kinds = []
    while (outcome := await crawl.step()) is not None:
        kinds.append(outcome.kind)
        assert CANARY not in repr(outcome)
    assert kinds == ["item", "redirected"]
    assert crawl.report().counts == {"redirected": 1}


@EACH
async def test_a_known_page_that_the_pass_did_not_reach(page: str, target: str) -> None:
    w = site(page, target, max_depth=0)
    w.view.add(f"{SITE}/", SITE + page)
    connector = w.connector()
    found = await connector.discover(w.source)
    assert [item.ref.external_id for item in found.items] == [f"{SITE}/"]
    assert SITE + target in w.asked()
    await assert_gone(w, page, connector)


@EACH
async def test_fetch_and_permissions_by_themselves(page: str, target: str) -> None:
    await assert_gone(site(page, target), page)


async def test_it_is_charged_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The report counts such a page once whether its target is offered again or not, so what the
    pass holds shows it: there is room for four addresses, and ``last``, the longest,
    is found last."""
    page, target = ELSEWHERE[0]
    last = "/last" + "t" * 40
    pages = {"/": html(page, "/on"), "/on": html(last), last: html(title="Last")}
    w = web(addressed(pages | {page: redirect(target), target: SHUT}), RULE)
    held = [SITE + path for path in ("/", page, "/on", last)]
    whole = sum(budget_calc.charge_known(text) for text in held)
    for budget, items in ((whole, {"/", "/on", last}), (whole - 1, {"/", "/on"})):
        monkeypatch.setattr(budget_calc, "CRAWL_URL_BYTES", budget)
        batches, _ = await drain(w.connector(), w.source)
        changes = {c.external_id: c.kind for batch in batches for c in batch.changes}
        assert {text for text, kind in changes.items() if kind == "added"} == {
            SITE + path for path in items
        }


async def test_a_transient_pass_reports_it_all_the_same() -> None:
    """The amendment of 2026-12-24, 3: what the page itself answered is reported by ``changes``;
    nothing is concluded from the page behind the robots.txt that cannot be read."""
    page, target = ELSEWHERE[0]
    pages = {"/": html(f"{OTHER}/b", page), page: redirect(target), target: SHUT}
    pages |= {f"{OTHER}/robots.txt": status(500), f"{OTHER}/b": html(title="B")}
    w = web(addressed(pages), RULE | {"include": BOTH})
    w.view.add(f"{SITE}/", SITE + page, f"{OTHER}/b")
    batches, _ = await drain(w.connector(), w.source)
    changes = {c.external_id: c.kind for batch in batches for c in batch.changes}
    assert changes == {f"{SITE}/": "added", SITE + page: "deleted"}
    with pytest.raises(CrawlIncomplete):
        await w.connector().discover(w.source)


@pytest.mark.parametrize(
    ("page", "location"),
    [
        ("/~a", "/%7Ea"),
        ("/a%2Fb", "/a%2fb"),
        ("/~a", f"{SITE}:443/%7ea"),
        ("/~a", "/~a?utm_source=x"),
        ("/a..b", "/a%2e%2eb"),
        ("/.../a", "/%2e%2e%2e/a"),
        ("/a?p=/../x/.", "/%61?p=/../x/."),
    ],
)
async def test_another_spelling_without_a_dot_segment_is_still_the_page(
    page: str, location: str
) -> None:
    """Criterion 4."""
    asked = SITE + location.removeprefix(f"{SITE}:443")  # the fetch layer drops the port
    same = html(title="Same")
    pages = {f"{SITE}/": html(SITE + page), SITE + page: redirect(location), asked: same}
    w = web(pages, RULE | {"drop_query_params": [{"prefix": "utm_"}]})
    connector = w.connector()
    batches, _ = await drain(connector, w.source)
    assert asked in w.asked()
    changes = {c.external_id: c for batch in batches for c in batch.changes}
    assert changes[SITE + page].source_revision == identity_policy.revision_of(same.body)
    evidence = await connector.permissions(w.source, ref(page))
    assert {p.value for p in evidence.principals} == {connector_api.PUBLIC}
    assert (await w.connector().fetch(w.source, ref(page))).content == same.body


# --- through the engine ---


async def synced(e: Engine) -> None:
    await e.sync()


async def reconciled_by_itself(e: Engine) -> None:
    """The pass is cut before the page, so the reconcile asks for it alone (M12-53)."""
    await e.configure(max_depth=0)
    await e.reconcile()


@pytest.mark.parametrize("run", [synced, reconciled_by_itself])
async def test_a_page_that_was_stored_goes_and_leaves_no_trace(
    start: Start,
    run: Callable[[Engine], Any],
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    page, target = ELSEWHERE[0]
    pages = {"/": html(page, title="Home"), page: html(title="Stored")}
    async with start(pages, RULE) as e:
        await e.sync()
        assert await e.shown() == {"/", page}
        e.put({page: redirect(target), target: SHUT})
        e.asked_by()
        await run(e)
        assert e.asked_by().count(target) == 1
        assert await e.live() == await e.shown() == {"/"}
        tables = await e.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        held = [str(await e.rows(f'SELECT * FROM "{name}"')) for (name,) in tables]
        assert any(page in table for table in held)
    logging.getLogger("brain").debug("a probe")
    captured = capsys.readouterr()
    logged = "".join(f"{x.getMessage()} {x.exc_text} {x.__dict__}" for x in caplog.records)
    assert "a probe" in logged
    for text in (*held, logged, captured.out, captured.err):
        assert CANARY not in text
        assert "%2e" not in text.lower()
