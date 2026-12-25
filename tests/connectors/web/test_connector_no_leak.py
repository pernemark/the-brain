"""Criterion 11 of M04-4: no page, header or robots text leaves the connector.

The canary is placed in turn in a page body, a ``<title>``, an ``href`` that is refused, an
``X-Robots-Tag``, a ``Location`` header (out of scope, malformed, a downgrade, a private address, a
port that is not allowed, and an in-scope target disallowed by robots.txt) and a 500 body. It must
appear in no exception (``str``, ``repr``, ``args``, ``__cause__``, ``__context__``), no report key,
no checkpoint, no change or listing field other than a page's own title, and no log record at
``DEBUG`` on the root logger. Every host is under ``.test`` and every page is synthetic.
"""

from __future__ import annotations

import dataclasses
import logging

import pytest

from brain.connectors.web.connector import WebConnector
from brain.core import connector_api

from .crawl_support import HTML, SITE, Page, Web, drain, html, redirect, status, text, web

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-WEBPAGE"


def clean_error(error: BaseException | None) -> None:
    seen = 0
    while error is not None and seen < 10:
        shown = str(error) + repr(error) + repr(error.args)
        assert CANARY not in shown, type(error).__name__
        clean_error(error.__cause__)
        error = error.__context__
        seen += 1


def clean_logs(caplog: pytest.LogCaptureFixture) -> None:
    for record in caplog.records:
        assert CANARY not in record.getMessage()
        assert CANARY not in str(record.args)
        assert CANARY not in str(record.exc_info)
        assert CANARY not in repr(vars(record))
    assert CANARY not in caplog.text


def clean_fields(value: object, *, title_allowed: bool) -> None:
    for field in dataclasses.fields(value):  # type: ignore[arg-type]
        shown = repr(getattr(value, field.name))
        if field.name == "title" and title_allowed:
            continue
        if field.name == "content":
            continue
        assert CANARY not in shown, field.name


PLACES: dict[str, dict[str, Page]] = {
    "body": {f"{SITE}/p": html(title="Body", body=f"<p>{CANARY}</p><!-- {CANARY} -->")},
    "title": {f"{SITE}/p": html(title=CANARY)},
    "refused href": {
        f"{SITE}/p": html(
            f"https://far.test/{CANARY}",
            f"javascript:{CANARY}",
            f"ftp://site.test/{CANARY}",
            f"http://site.test/{CANARY}",
            f"https://site.test:99999/{CANARY}",
            f"//[{CANARY}]/x",
            title="Links",
        )
    },
    "x-robots-tag": {
        f"{SITE}/p": Page(
            200,
            (("Content-Type", HTML), ("X-Robots-Tag", f"{CANARY}: noindex, nofollow {CANARY}")),
            html(title="Tagged").body,
        )
    },
    "location": {f"{SITE}/p": redirect(f"https://far.test/{CANARY}")},
    # an in-scope redirect target that robots.txt disallows: the fetch layer follows it, the
    # crawl never offers it, and its URL text must not reach the ItemGone that fetch raises
    "in-scope location": {
        f"{SITE}/robots.txt": text("User-agent: *\nDisallow: /private/\n"),
        f"{SITE}/p": redirect(f"{SITE}/private/{CANARY}"),
        f"{SITE}/private/{CANARY}": html(title="Target"),
    },
    "bad location": {f"{SITE}/p": redirect(f"http://[{CANARY}]/")},
    "downgrade location": {f"{SITE}/p": redirect(f"http://site.test/{CANARY}")},
    # refused after the page itself had answered, so the page is asked a second time (M12-48)
    "private location": {f"{SITE}/p": redirect(f"https://10.0.0.5/{CANARY}")},
    "port location": {f"{SITE}/p": redirect(f"https://site.test:8443/{CANARY}")},
    "500 body": {
        f"{SITE}/p": status(500, (("Content-Type", "text/plain"),), CANARY.encode("utf-8"))
    },
}


def site(place: str) -> Web:
    pages = {f"{SITE}/": html("/p", title="Home"), **PLACES[place]}
    return web(pages)


async def call(make: object) -> object:
    try:
        return await make()  # type: ignore[operator]
    except connector_api.ConnectorError as error:
        clean_error(error)
        return None


@pytest.mark.parametrize("place", list(PLACES))
async def test_the_canary_does_not_leave(place: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    w = site(place)
    connector = w.connector()
    batches, checkpoint = await drain(connector, w.source)
    assert CANARY not in checkpoint.value
    for batch in batches:
        assert CANARY not in batch.next_checkpoint.value
        for change in batch.changes:
            clean_fields(change, title_allowed=place == "title")

    crawl = w.crawl()
    await crawl.start()
    while await crawl.step() is not None:
        pass
    report = crawl.report()
    assert all(CANARY not in key for key in report.counts)
    assert CANARY not in repr(report)
    assert all(CANARY not in url.text + reason for url, reason in crawl.uncrawled())

    discovery = await call(lambda: connector.discover(w.source))
    if isinstance(discovery, connector_api.Discovery):
        for item in discovery.items:
            clean_fields(item, title_allowed=False)
            clean_fields(item.ref, title_allowed=False)

    for target in (f"{SITE}/", f"{SITE}/p", f"https://far.test/{CANARY}"):
        ref = connector_api.ItemRef(target, "p")
        for fresh in (connector, WebConnector(sleep=w.clock.sleep, clock=w.clock.clock)):
            fetched = await call(lambda fresh=fresh, ref=ref: fresh.fetch(w.source, ref))
            if isinstance(fetched, connector_api.FetchedItem) and target != f"{SITE}/p":
                clean_fields(fetched, title_allowed=False)
            evidence = await call(lambda fresh=fresh, ref=ref: fresh.permissions(w.source, ref))
            assert CANARY not in repr(evidence)
    clean_logs(caplog)


async def test_the_title_is_the_one_exception(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    w = site("title")
    connector = w.connector()
    batches, _ = await drain(connector, w.source)
    titles = [c.title for b in batches for c in b.changes if c.external_id == f"{SITE}/p"]
    assert titles == [CANARY]
    fetched = await connector.fetch(w.source, connector_api.ItemRef(f"{SITE}/p", "p"))
    assert fetched.title == CANARY
    clean_logs(caplog)


async def test_an_unexpected_error_carrying_page_text_is_not_wrapped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The connector adds no page text of its own to an error it lets through."""
    from brain.connectors.web import polite_fetch

    class Boom(RuntimeError):
        pass

    async def explode(*args: object, **kwargs: object) -> None:
        raise Boom("fixed")

    w = site("body")
    connector = w.connector()
    await drain(connector, w.source)
    monkeypatch.setattr(polite_fetch.PoliteFetcher, "get", explode)
    with pytest.raises(Boom) as raised:
        await WebConnector().fetch(w.source, connector_api.ItemRef(f"{SITE}/p", "p"))
    clean_error(raised.value)


async def test_an_in_scope_redirect_target_stays_out_of_the_fetch_error() -> None:
    """Security review of M04-4: ``fetch`` of a page that redirects raises ``ItemGone`` that
    names neither the requested URL's target nor anything else from the response."""
    w = site("in-scope location")
    for connector in (w.connector(), WebConnector(sleep=w.clock.sleep, clock=w.clock.clock)):
        with pytest.raises(connector_api.ItemGone) as raised:
            await connector.fetch(w.source, connector_api.ItemRef(f"{SITE}/p", "p"))
        clean_error(raised.value)
    assert f"{SITE}/private/{CANARY}" in w.asked()  # the fetch layer did follow the redirect
