"""An old form in Chrome, against the real console process (``docs/work/M13-40.md`` criteria 1, 2
and 4): somebody else changes the address, enters the credential for it and puts the first address
back, and nothing that the form sends then approves that credential. What a job would read is read
by the engine's own source. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from brain.config import Settings
from brain.core.catalog import secret_bindings, sources
from brain.core.connector_errors import SecretUnavailable
from brain.core.engine_source import Loaded, source_for
from tests.console.chrome import Browser, chrome_path
from tests.console.fake import FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_support import FORM_HOLD
from tests.console.stub import Stub
from tests.worker.console_process import API, ENTERED, VALUE, ConsoleProcess, Site, started, stated

A = {**ENTERED, "url": "https://a.example.org"}
B = {**ENTERED, "url": "https://b.example.org"}
SPACE = {**A, "space": "ENG"}
FOR_B, AGAIN = "canary-value-for-b", "canary-entered-again"
NAME = "canary-wiki"
CHANGED = (
    "This source has changed since this form was filled, or an answer was lost. Load the current "
    "settings to see what is saved and approved. A stored credential may have been entered for "
    "other settings: when you are not sure, enter it again."
)
UNAPPROVED = (
    "Stored, not approved for these settings. If you do not know for which address it was entered, "
    "enter it again."
)
APPROVED = f"{NAME} is saved and its credential is approved."
# The first request to this path waits in the page until the test lets it go.
HOLD = """
(() => { const send = window.fetch; window.held = null;
  window.fetch = (path, init) => String(path).endsWith($0) && window.held === null
    ? new Promise((go) => { window.held = () => go(send(path, init)); }) : send(path, init); })()
"""


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    found = Site(own_database_url, tmp_path)
    found.identity()
    return found


@pytest.fixture
def chrome() -> Iterator[Browser]:
    found = Browser(chrome_path())
    try:
        yield found
    finally:
        found.close()


@contextmanager
def signed_in(site: Site, chrome: Browser) -> Iterator[Operator]:
    page = Page(chrome, f"http://127.0.0.1:{site.port}")
    try:
        page.open()
        # Only `sign_in` reads the stub, and only without a token.
        someone = Operator(page, cast(Stub, None), FakeConsole())
        someone.sign_in(site.token)
        yield someone
    finally:
        page.finish()


def job_reads(site: Site, source_id: str) -> str | None:
    """What the next job of the source reads; None when the engine refuses."""

    async def read() -> str | None:
        settings = Settings(secrets_dir=site.fields["secrets_dir"], source_secrets_dir=site.entered)
        async with await psycopg.AsyncConnection.connect(site.url, autocommit=True) as conn:
            row = await sources.get(conn, UUID(source_id))
            assert row is not None
            loaded = Loaded(row, await secret_bindings.get(conn, row.id))
        try:
            return (await source_for(loaded, settings)).secret("token_ref").reveal()
        except SecretUnavailable:
            return None

    return asyncio.run(read())


def put(process: ConsoleProcess, source: dict[str, Any], settings: Any) -> dict[str, Any]:
    body = {**stated(source), "schedule": None, "reconcile_schedule": None, "settings": settings}
    return process.source("PUT", f"/{source['id']}", body)


def store(process: ConsoleProcess, source: dict[str, Any], value: str) -> dict[str, Any]:
    body = {**stated(source), "value": value}
    return process.source("PUT", f"/{source['id']}/credentials/token", body)


def approve(process: ConsoleProcess, source: dict[str, Any]) -> dict[str, Any]:
    body = {**stated(source), "references": ["console:token"]}
    return process.source("POST", f"/{source['id']}/approve", body)


def away_and_back(process: ConsoleProcess, source_id: str) -> None:
    """Somebody else, whatever the source is now."""
    now = process.source("GET", f"/{source_id}")
    other = store(process, put(process, now, B), FOR_B)
    put(process, other, now["settings"])


def prepared(process: ConsoleProcess, *, approved: bool) -> Row:
    source = store(process, process.add(A), VALUE)
    if approved:
        approve(process, source)
    return Row(NAME, "synthetic", id=source["id"])


def press(someone: Operator) -> None:
    """The main button; and where a stored credential could go to another address than the one it
    was entered for, the button that has to be held then (``docs/work/M13-41.md`` decision 5)."""
    page = someone.page
    someone.press_main()
    page.wait("Boolean(window.held) || !document.querySelector('#main [aria-busy=true]')")
    if page.exists(FORM_HOLD):
        hold(page)


def hold(page: Page) -> None:
    x, y = page.point(FORM_HOLD)
    page.mouse("mouseMoved", x, y)
    page.mouse("mousePressed", x, y)
    page.wait("!document.querySelector($0)", FORM_HOLD)
    page.mouse("mouseReleased", x, y)


def stopped(someone: Operator, site: Site, row: Row) -> None:
    """The form says what to do, nothing is approved, and nothing goes on."""
    page = someone.page
    page.wait_text(CHANGED)
    someone.idle()
    assert job_reads(site, row.id) is None
    before = site.sql("SELECT updated_at FROM sources")
    someone.press_main()
    page.wait_text("Load the current settings first.")
    someone.idle()
    assert site.sql("SELECT updated_at FROM sources") == before
    assert job_reads(site, row.id) is None


def goes_on(someone: Operator, site: Site, row: Row) -> None:
    """Loaded, the form says what it cannot know; entered again, the credential is approved."""
    page = someone.page
    page.click("Load the current settings")
    page.wait_text(UNAPPROVED)
    someone.idle()
    page.fill("Access token", AGAIN)
    someone.press_main()
    page.wait_text(APPROVED)
    someone.idle()
    assert job_reads(site, row.id) == AGAIN
    assert UNAPPROVED not in page.visible_text()


@pytest.mark.parametrize(("approved", "settings"), [(False, None), (False, SPACE), (True, SPACE)])
def test_a_form_that_was_open_over_the_scene_approves_nothing(
    site: Site, chrome: Browser, approved: bool, settings: Any
) -> None:
    with started(site) as process:
        row = prepared(process, approved=approved)
        with signed_in(site, chrome) as someone:
            someone.edit(row)
            assert (UNAPPROVED in someone.page.visible_text()) is not approved
            if settings is not None:
                someone.page.fill("Settings", json.dumps(settings))
            away_and_back(process, row.id)
            press(someone)
            stopped(someone, site, row)
            assert process.source("GET", f"/{row.id}")["settings"] == A
            goes_on(someone, site, row)


@pytest.mark.parametrize("typed", [False, True], ids=["after its save", "after its store"])
def test_the_scene_between_two_requests_of_the_form_stops_the_approval(
    site: Site, chrome: Browser, typed: bool
) -> None:
    """The approval is held in the page, with the state of the form's own last answer."""
    with started(site) as process:
        row = prepared(process, approved=True)
        with signed_in(site, chrome) as someone:
            page = someone.page
            someone.edit(row)
            page.js(HOLD, "/approve")
            page.fill("Settings", json.dumps(SPACE))
            if typed:
                page.fill("Access token", "canary-of-the-form")
            press(someone)
            page.wait("window.held !== null")
            now = process.source("GET", f"/{row.id}")
            assert now["settings"] == SPACE
            assert site.file(row.id).read_text() == ("canary-of-the-form" if typed else VALUE)
            away_and_back(process, row.id)
            page.js("window.held()")
            stopped(someone, site, row)
            goes_on(someone, site, row)


def test_the_form_at_switch_on_gets_no_new_state(site: Site, chrome: Browser) -> None:
    """The source is on when the form asks for it, so the server looks at no credential."""
    with started(site) as process:
        row = prepared(process, approved=False)
        with signed_in(site, chrome) as someone:
            page = someone.page
            someone.edit(row)
            press(someone)
            page.wait_text(APPROVED)
            someone.idle()
            press(someone)
            page.wait_text("Test passed: ")
            someone.idle()
            assert someone.main_button() == "Switch on"
            assert job_reads(site, row.id) == VALUE
            now = process.source("GET", f"/{row.id}")
            process.source("POST", f"/{row.id}/enable", stated(now))
            away_and_back(process, row.id)
            press(someone)
            stopped(someone, site, row)
            goes_on(someone, site, row)


def test_ordinary_work_in_one_form_is_not_refused(site: Site, chrome: Browser) -> None:
    """Saved, tested, switched on, then edited with another credential, and saved again; and an
    approval whose answer was lost is `changed` when it is sent again, and shows after loading."""
    with started(site) as process:
        row = prepared(process, approved=False)
        with signed_in(site, chrome) as someone:
            page = someone.page
            someone.edit(row)
            for told in (APPROVED, "Test passed: ", f"{NAME} is on."):
                press(someone)
                page.wait_text(told)
                someone.idle()
            page.fill("Settings", json.dumps(B))
            page.fill("Access token", FOR_B)
            press(someone)
            page.wait(
                "[...document.querySelectorAll('#main .actions .primary')]"
                ".some(e => e.textContent === 'Test connection')"
            )
            someone.idle()
            assert job_reads(site, row.id) == FOR_B
            # The approval arrives, and its answer does not.
            page.js(
                "(() => { const send = window.fetch; window.fetch = async (path, init) => {"
                " const answer = await send(path, init); if (!path.endsWith('/approve'))"
                " return answer; window.fetch = send; throw new TypeError('synthetic'); }; })()"
            )
            page.fill("Settings", json.dumps(SPACE))
            press(someone)
            page.wait_text("The connection was lost.")
            someone.idle()
            assert job_reads(site, row.id) == FOR_B
            press(someone)
            page.wait_text(CHANGED)
            someone.idle()
            page.click("Load the current settings")
            page.wait("!document.querySelector('[aria-busy=true]')")
            page.wait(
                "[...document.querySelectorAll('#main .actions .primary')]"
                ".some(e => e.textContent === 'Test connection')"
            )
            assert UNAPPROVED not in page.visible_text()
        assert process.send("GET", API).status_code == 200
