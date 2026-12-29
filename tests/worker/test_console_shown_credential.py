"""Which credential is stored, and where it goes, in Chrome against the real console process
(``docs/work/M13-41.md`` criteria 1, 6 and 7): a value that somebody else has entered since the form
was filled is not approved for the address in the form, and a stored one goes to another address
only after a hold. What a job would read is read by the engine's own source. Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from tests.console.chrome import Browser
from tests.console.fake import Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_support import FORM_HOLD
from tests.console.stub import Stub
from tests.worker.console_process import API, VALUE, ConsoleProcess, Site, started, stated
from tests.worker.test_console_shown_state import (
    AGAIN,
    APPROVED,
    CHANGED,
    NAME,
    UNAPPROVED,
    approve,
    chrome,
    hold,
    job_reads,
    press,
    signed_in,
    site,
    store,
)

__all__ = ["Stub", "chrome", "site"]
A: dict[str, Any] = {
    "base_url": "https://a.example.org",
    "token_ref": "console:token",
    "spaces": [{"key": "ENG"}],
}
B = {**A, "base_url": "https://b.example.org"}
SPACE = {**A, "spaces": [{"key": "OPS"}]}
SECOND = "canary-of-the-second-operator"
DATE = r"\d{1,2} \p{L}+ \d{4}, \d\d:\d\d UTC"
ASKED = "It may have been entered for another address. Hold the button to go on, or enter it again."
SMB: dict[str, Any] = {
    "backend": "smb",
    "host": "files.example.org",
    "share": "team",
    "username_ref": "synthetic-user",
    "password_ref": "console:token",
    "principal_host": "files.example.org",
    "base_url": "https://files.example.org/",
}
WEB: dict[str, Any] = {
    "seeds": [{"url": "https://docs.example.org/"}],
    "include": [{"host": "docs.example.org"}],
    "token_ref": "console:token",
}


@contextmanager
def form(
    site: Site,
    chrome: Browser,
    settings: Any = None,
    kind: str = "confluence",
    *,
    approved: bool = True,
    on: bool = False,
) -> Iterator[tuple[ConsoleProcess, Operator, Row]]:
    """The form of a source whose credential is stored, of a type whose addresses the page knows."""
    with started(site, kind=kind) as process:
        source = store(process, process.add(A if settings is None else settings, kind=kind), VALUE)
        if approved:
            names = [each["name"] for each in source["references"]]
            body = {**stated(source), "references": names}
            source = process.source("POST", f"/{source['id']}/approve", body)
        if on:
            process.source("POST", f"/{source['id']}/enable", stated(source))
        row = Row(NAME, kind, id=source["id"])
        with signed_in(site, chrome) as someone:
            someone.edit(row)
            yield process, someone, row


def now(process: ConsoleProcess, row: Row) -> dict[str, Any]:
    return process.source("GET", f"/{row.id}")


def write(page: Page, settings: Any) -> None:
    page.fill("Settings", json.dumps(settings))


def asked(someone: Operator) -> str:
    """Press the main button; the form wants a hold, and has sent nothing that writes."""
    someone.press_main()
    someone.page.wait("document.querySelector($0)", FORM_HOLD)
    someone.idle()
    return someone.page.text("#main .actions + .is-alarm")


def dated(page: Page, text: str) -> bool:
    return bool(page.js("new RegExp($0, 'u').test(document.body.innerText)", text))


@pytest.mark.parametrize("approved", [True, False])
@pytest.mark.parametrize("on", [True, False])
def test_a_value_entered_for_a_does_not_go_to_b(
    site: Site, chrome: Browser, approved: bool, on: bool
) -> None:
    with form(site, chrome, approved=approved, on=approved and on) as (process, someone, row):
        page = someone.page
        if on and not approved:  # it is on, and somebody has taken the approval away
            approve(process, now(process, row))
            process.source("POST", f"/{row.id}/enable", stated(now(process, row)))
            process.source("POST", f"/{row.id}/unapprove", {})
            someone.go("")
            someone.edit(row)
        store(process, now(process, row), SECOND)
        before = now(process, row)
        write(page, B)
        press(someone)
        page.wait_text(CHANGED)
        someone.idle()
        assert now(process, row) == before
        assert before["settings"] == A
        assert job_reads(site, row.id) == (SECOND if approved else None)  # for A
        page.click("Load the current settings")
        page.wait("document.querySelector('.code').value.includes('a.example.org')")
        someone.idle()
        at = f"Stored on {DATE}\\. Enter a value" if approved else f"It was stored on {DATE}\\."
        assert dated(page, at)
        write(page, B)
        assert ASKED in asked(someone)
        assert now(process, row) == before
        hold(page)
        page.wait_text(APPROVED)
        someone.idle()
        assert job_reads(site, row.id) == SECOND  # the person has said so


@pytest.mark.parametrize("own", [False, True], ids=["after its save", "after its own store"])
def test_a_value_that_is_replaced_before_the_approval(
    site: Site, chrome: Browser, own: bool
) -> None:
    """The approval waits in the page, with the state of the form's own last answer."""
    with form(site, chrome) as (process, someone, row):
        page = someone.page
        page.js(
            "(() => { const send = window.fetch; window.held = null; window.fetch = (path, init) =>"
            " String(path).endsWith('/approve') && window.held === null ? new Promise((go) => {"
            " window.held = () => go(send(path, init)); }) : send(path, init); })()"
        )
        write(page, B)
        if own:
            page.fill("Access token", AGAIN)
        press(someone)
        page.wait("window.held !== null")
        store(process, now(process, row), SECOND)
        page.js("window.held()")
        page.wait_text(CHANGED)
        someone.idle()
        assert now(process, row)["settings"] == B
        assert job_reads(site, row.id) is None


def test_a_value_that_is_replaced_while_the_form_asks(site: Site, chrome: Browser) -> None:
    with form(site, chrome) as (process, someone, row):
        write(someone.page, B)
        asked(someone)
        store(process, now(process, row), SECOND)
        hold(someone.page)
        someone.page.wait_text(CHANGED)
        someone.idle()
        assert now(process, row)["settings"] == A
        assert job_reads(site, row.id) == SECOND


def test_two_tabs(site: Site, chrome: Browser) -> None:
    """One person with the form open twice: what the first tab stores, the second has not shown."""
    with form(site, chrome) as (process, first, row), signed_in(site, chrome) as second:
        second.edit(row)
        first.page.fill("Access token", AGAIN)
        first.press_main()
        first.page.wait_text(APPROVED)
        first.idle()
        write(second.page, B)
        press(second)
        second.page.wait_text(CHANGED)
        second.idle()
        assert now(process, row)["settings"] == A
        assert job_reads(site, row.id) == AGAIN


def test_let_go_a_click_that_no_hold_can_precede_and_escape(site: Site, chrome: Browser) -> None:
    with form(site, chrome) as (process, someone, row):
        page = someone.page
        before = now(process, row)
        write(page, B)
        said = asked(someone)
        assert "goes to https://b.example.org:443 (https://b.example.org) now. " in said
        page.click(None, FORM_HOLD)
        page.quiet()
        page.js("document.querySelector($0).click()", FORM_HOLD)
        page.wait("document.querySelector('dialog')?.open")
        page.key("Escape")
        page.wait("!document.querySelector('dialog')?.open")
        page.quiet()
        assert now(process, row) == before
        # A direct request is refused for what was not shown, and for nothing else.
        old = {**stated(before), "schedule": None, "reconcile_schedule": None, "settings": B}
        store(process, before, SECOND)
        approval = {**stated(before), "references": ["console:token"]}
        for method, end, body in (("PUT", "", old), ("POST", "/approve", approval)):
            response = process.send(method, f"{API}/{row.id}{end}", body)
            assert (response.status_code, response.json()["error"]["code"]) == (409, "changed")


# Each is another address than the one for which the credential is stored: written otherwise,
# another port, another share, all subdomains, one more, and one too long to be shown whole.
OTHERS: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {
    "confluence": (
        A,
        [
            {"base_url": "https://A.example.org"},
            {"base_url": "https://a.example.org."},
            {"base_url": "https://a.example.org:443"},
            {"base_url": "https://a.example.org:8443"},
            {"base_url": "https://a.example.org/second"},
            {"base_url": "https://a.example.org/" + "a" * 3000},
        ],
    ),
    "files": (SMB, [{"share": "archive"}, {"port": 1445}]),
    "web": (
        WEB,
        [
            {"include": [{"host": "docs.example.org", "subdomains": True}]},
            {"include": [*WEB["include"], {"host": "b.example.org"}]},
        ],
    ),
}


@pytest.mark.parametrize("kind", OTHERS)
def test_what_the_server_says_of_another_address_brings_a_hold(
    site: Site, chrome: Browser, kind: str
) -> None:
    before, changes = OTHERS[kind]
    with form(site, chrome, before, kind) as (process, someone, row):
        page = someone.page
        for change in changes:
            write(page, {**before, **change})
            assert not page.exists(FORM_HOLD), change  # an edit takes the question back
            assert ASKED in asked(someone), change
            assert now(process, row)["settings"] == before
        write(page, before)  # changed back: nothing to ask, and nothing to send
        someone.press_main()
        page.wait_text("Test connection")
        assert not page.exists(FORM_HOLD)
        assert now(process, row)["settings"] == before
        write(page, {**before, **changes[-1]})
        asked(someone)
        hold(page)
        someone.idle()
        page.wait_text("Test connection")
        found = now(process, row)
        assert found["settings"] == {**before, **changes[-1]}
        assert found["credential_state"] == "ready"


def test_two_changes_one_after_the_other_and_back(site: Site, chrome: Browser) -> None:
    with form(site, chrome) as (process, someone, row):
        page = someone.page
        for place in ("https://b.example.org", "https://c.example.org", A["base_url"]):
            write(page, {**A, "base_url": place})
            assert f"({place}) now." in asked(someone)
            hold(page)
            page.wait("!document.querySelector('.actions .primary').hidden")
            page.wait_text("Test connection")
            someone.idle()
            assert now(process, row)["settings"]["base_url"] == place
            assert job_reads(site, row.id) == VALUE


def test_ordinary_work_has_no_hold(site: Site, chrome: Browser) -> None:
    """Another space, a new address with its credential, and an edit after them."""
    with form(site, chrome) as (process, someone, row):
        page = someone.page
        for count, (settings, value) in enumerate(((SPACE, ""), (B, AGAIN), ({**B, "n": 1}, ""))):
            write(page, settings)
            page.fill("Access token", value)
            someone.press_main()
            page.wait(
                "document.querySelector('#main .actions .primary')?.textContent"
                " === 'Test connection'"
            )
            someone.idle()
            assert not page.exists(FORM_HOLD), count
            assert now(process, row)["settings"] == settings
            assert job_reads(site, row.id) == (VALUE if count == 0 else AGAIN)
        assert UNAPPROVED not in page.visible_text()


def test_two_credentials_one_after_the_other(site: Site, chrome: Browser) -> None:
    """Both entered in one go for another address: each store has the state of the one before."""
    two = {**A, "private_key_ref": "console:private_key"}
    with form(site, chrome) as (process, someone, row):
        page = someone.page
        write(page, {**two, "base_url": B["base_url"]})
        page.fill("Access token", AGAIN)
        page.fill("Credential 1 of 2", SECOND)
        someone.press_main()
        page.wait_text(APPROVED)
        someone.idle()
        assert not page.exists(FORM_HOLD)
        found = now(process, row)
        assert found["credential_state"] == "ready"
        assert all(each["stored_at"] for each in found["references"])
