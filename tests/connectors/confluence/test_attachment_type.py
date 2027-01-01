"""A page that answers the download of an attachment is not its content (M06-24). Synthetic."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.confluence.errors import ConfluenceError
from brain.connectors.confluence.items_policy import page_for_file
from brain.core.connector_api import ItemRef
from brain.core.content_store import hash_bytes
from brain.core.fetch_adapters import Hop
from brain.testing.fake_fetch import Exchange, Replayed, ReplayTransport

from .engine_support import SiteRig, site_rig
from .model import Model
from .server import ORIGIN, basic_site, connector, source

pytestmark = pytest.mark.anyio

SIGN_IN = b"<html><body>CONF-CANARY-240 sign in to continue</body></html>"
HTML = (("Content-Type", "text/html"),)
REF = ItemRef("att2001", "ALPHA/x")
Headers = tuple[tuple[str, str], ...]


# --- one fetch ----------------------------------------------------------------------------------


def _answered(recorded: object, headers: Headers) -> ReplayTransport:
    """The basic site with att2001 recorded as ``recorded`` and its download answered with
    :data:`SIGN_IN` under ``headers``."""
    site = basic_site()
    att = site.contents[3]
    att["metadata"] = {} if recorded is None else {"mediaType": recorded}
    url = ORIGIN + att["_links"]["download"]
    served = [e for e in site.exchanges() if "/download/" not in e.url]
    return ReplayTransport([*served, Exchange("GET", url, 200, headers, SIGN_IN, (), 100)])


async def _fetch(recorded: object, headers: Headers) -> Any:
    transport = _answered(recorded, headers)
    return await connector().fetch(source(transport, "ALPHA"), REF)


def _typed(*values: str) -> Headers:
    return tuple(("Content-Type", value) for value in values)


REFUSED = {
    "plain": ("application/pdf", _typed("text/html")),
    "xhtml": ("application/pdf", _typed("application/xhtml+xml")),
    "a charset": ("application/pdf", _typed("text/html; charset=utf-8")),
    "capitals": ("application/pdf", _typed("TEXT/HTML;Charset=UTF-8")),
    "a malformed parameter": ("application/pdf", _typed("text/html;;=")),
    "a text file": ("text/plain", _typed("text/html")),
    "recorded with a parameter": ("text/plain;charset=utf-8", _typed("text/html")),
}
STORED = {
    # recorded as HTML, or without a usable type: the file itself may be the page
    "recorded as html": ("text/html", _typed("text/html")),
    "recorded as xhtml": ("application/xhtml+xml", _typed("text/html")),
    "recorded as html, capitals": ("Text/HTML;charset=utf-8", _typed("text/html")),
    "no recorded type": (None, _typed("text/html")),
    "an unusable recorded type": ("not a type", _typed("text/html")),
    "recorded as octet-stream": ("Application/Octet-Stream", _typed("text/html")),
    # the answer is not HTML, or gives no single valid type
    "as octet-stream": ("application/pdf", _typed("application/octet-stream")),
    "without a type": ("application/pdf", ()),
    "as another type": ("application/pdf", _typed("text/plain")),
    "as a type that only starts alike": ("application/pdf", _typed("text/html-sandboxed")),
    "a malformed type": ("application/pdf", _typed("text/html, text/html")),
    "a type given twice": ("application/pdf", _typed("text/html", "text/html")),
}


@pytest.mark.parametrize("case", REFUSED)
async def test_a_page_in_place_of_the_file_is_an_error(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ConfluenceError) as caught:
        await _fetch(*REFUSED[case])
    assert caught.value.reason == "attachment_type"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    said = [repr(caught.value), str(caught.value)]
    said += [f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in caplog.records]
    assert any("'reason': 'attachment_type'" in line for line in said)
    # criterion 6: nothing of the answer, its type or the attachment's name
    for word in ("CONF-CANARY", "sign in to continue", "text/html", "xhtml", "att2001"):
        assert not [line for line in said if word.lower() in line.lower()], word


@pytest.mark.parametrize("case", STORED)
async def test_what_cannot_be_told_from_the_file_is_stored(case: str) -> None:
    found = await _fetch(*STORED[case])
    assert found.content == SIGN_IN


def test_the_rule() -> None:
    assert page_for_file("application/pdf", "text/html")
    assert not page_for_file("application/pdf", None)


# --- the engine ---------------------------------------------------------------------------------


@pytest.fixture(params=[False, True], ids=["token", "password"])
async def engine(
    request: pytest.FixtureRequest,
    engine_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[SiteRig]:
    async with site_rig(engine_url, tmp_path, monkeypatch, password=request.param) as made:
        yield made


def _as_pdf(model: Model) -> None:
    real = model.body

    def body(ident: str) -> Any:
        made = real(ident)
        if ident == "att2001":
            made["metadata"] = {"mediaType": "application/pdf"}
        return made

    model.body = body  # type: ignore[method-assign]


_OF_ATT2001 = "CONF-CANARY-6-att2001"


def _sign_in(rig: SiteRig) -> list[bool]:
    """The download of att2001 is answered with the sign-in page while ``on[0]``."""
    on = [True]
    real = rig.transport.send

    async def send(hop: Hop) -> Replayed:
        if on[0] and _OF_ATT2001 in hop.url.text:
            rig.transport.asked.append(hop)
            return Replayed(200, HTML, SIGN_IN)
        return await real(hop)

    rig.transport.send = send  # type: ignore[method-assign]
    return on


async def _revisions(rig: SiteRig) -> Sequence[tuple[Any, ...]]:
    return await rig.rows(
        "SELECT r.* FROM asset_revisions r JOIN assets a ON a.id = r.asset_id "
        "WHERE a.external_id = 'att2001' AND r.crawl_status = 'fetched' ORDER BY r.id"
    )


async def _current(rig: SiteRig) -> tuple[Any, ...]:
    """(source_revision, crawl_status, content_hash) of the current revision of att2001."""
    found = await rig.rows(
        "SELECT r.source_revision, r.crawl_status, r.content_hash FROM asset_revisions r "
        "JOIN assets a ON a.current_revision_id = r.id WHERE a.external_id = 'att2001'"
    )
    assert len(found) == 1
    return found[0]


def _downloads(rig: SiteRig) -> int:
    return sum(_OF_ATT2001 in hop.url.text for hop in rig.transport.asked)


async def _assert_no_page_kept(rig: SiteRig) -> None:
    # Search reads indexed revisions only: no blob and no revision holds the page.
    assert not await rig.store.exists(hash_bytes(SIGN_IN))
    assert not await rig.rows(
        "SELECT 1 FROM content_objects WHERE content_hash = %s", hash_bytes(SIGN_IN)
    )


async def test_the_item_fails_and_a_later_run_reads_it(engine: SiteRig) -> None:
    _as_pdf(engine.model)
    on = _sign_in(engine)
    await engine.sync()
    kind, _, counts = (await engine.runs())[-1]
    assert (kind, counts["failed"]) == ("backfill", 1)
    assert _downloads(engine) == 2  # and once more for the name it is shown under (M12-118)
    assert not await _revisions(engine)
    assert await _current(engine) == ("1", "failed", None)
    await _assert_no_page_kept(engine)
    # criterion 3: the other items of the run are read, with the same credential
    read = await engine.rows(
        "SELECT a.external_id FROM assets a JOIN asset_revisions r "
        "ON r.id = a.current_revision_id WHERE r.crawl_status = 'fetched'"
    )
    every = {i for i, node in engine.model.nodes.items() if node.space in engine.model.configured}
    assert {str(row[0]) for row in read} == every - {"att2001"}
    asked = [hop.url.text for hop in engine.transport.asked]
    refused = next(i for i, url in enumerate(asked) if _OF_ATT2001 in url)
    assert any("/download/" in url for url in asked[refused + 1 :])  # the password is sent again

    on[0] = False
    await engine.reconcile()
    assert len(await _revisions(engine)) == 1
    assert (await _current(engine))[:2] == ("1", "fetched")


async def test_an_earlier_revision_stays_as_it_is(engine: SiteRig) -> None:
    _as_pdf(engine.model)
    await engine.sync()
    before = await _revisions(engine)
    assert len(before) == 1
    engine.model.edit("att2001")
    _sign_in(engine)
    asked = _downloads(engine)
    await engine.sync()
    assert _downloads(engine) == asked + 2  # and once more for the name it is shown under
    assert (await engine.runs())[-1][2]["failed"] == 1
    assert await _revisions(engine) == before
    # the engine's record of any failed read of a new version: that version, without content
    assert await _current(engine) == ("2", "failed", None)
    await _assert_no_page_kept(engine)
