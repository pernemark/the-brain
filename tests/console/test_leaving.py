"""Leaving the page, and what the requests carry (``docs/work/M13-12.md`` criteria 4 and 8)."""

from __future__ import annotations

import time

import pytest

from tests.console.fake import FakeConsole
from tests.console.operator import Operator
from tests.console.page import LIMIT, Page
from tests.console.stub import HEADERS, TOKEN, Answer, Stub
from tests.console.test_sign_in import CANARY, everywhere

FIELD = "Operator token"
# What each request asked of the browser, as the browser itself reads the page's options.
RECORD_REQUESTS = """
(() => { const real = window.fetch; window.asked = [];
  window.fetch = (path, options) => {
    const { method, credentials, cache, referrerPolicy, redirect } = new Request(path, options);
    window.asked.push({ method, credentials, cache, referrerPolicy, redirect });
    return real(path, options);
  }; })()
"""


def hide(page: Page) -> None:
    """The browser puts the page away and may bring it back."""
    page.js(
        "void window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: $0 }))", True
    )


def test_a_typed_token_is_gone_before_the_first_sign_in(
    page: Page, stub: Stub, fake: FakeConsole
) -> None:
    page.fill(FIELD, CANARY)
    hide(page)
    assert page.value(FIELD) == ""
    assert CANARY not in everywhere(page)
    assert stub.requests == []
    Operator(page, stub, fake).sign_in()
    assert page.exists(".source-card")


def test_a_sign_in_under_way_ends_when_the_page_is_left(
    page: Page, stub: Stub, fake: FakeConsole
) -> None:
    gate = stub.hold("GET", "api/sources")
    page.fill(FIELD, TOKEN)
    page.click("Sign in", "button")
    gate.wait_arrived()
    page.fill(FIELD, CANARY)
    hide(page)
    assert page.value(FIELD) == ""
    # The request is aborted: the button waits no more, although the stub has not answered.
    page.wait("!document.querySelector('.sign-in [aria-busy=true]')")
    gate.release()
    page.quiet()
    assert page.exists(".sign-in")
    assert page.texts(".field-error") == []
    assert page.js("window.testTicks.length") == 1
    stub.forget()
    page.tick()
    page.quiet()
    assert stub.requests == []  # no session came of it
    Operator(page, stub, fake).sign_in()
    assert page.exists(".source-card")


def test_a_typed_token_is_gone_from_the_dialog_over_a_view(
    operator: Operator, page: Page, stub: Stub
) -> None:
    stub.once("POST", ".*", Answer(401, {}))
    operator.flip("docs-site")
    page.wait("document.querySelector('dialog .sign-in')")
    page.fill(FIELD, CANARY)
    hide(page)
    assert page.value(FIELD) == ""
    assert CANARY not in everywhere(page)
    assert page.js("document.querySelector('dialog').open")
    operator.sign_in()
    assert not page.exists("dialog")
    operator.flip("docs-site")
    page.wait_text("docs-site is off.")


def test_leaving_the_page_with_a_session_signs_out(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    operator.detail(fake.row("team-share"))
    hide(page)
    assert page.exists(".sign-in")
    assert "team-share" not in everywhere(page)
    stub.forget()
    page.tick()
    page.quiet()
    assert stub.requests == []
    operator.sign_in()
    assert page.exists(".source-card")


def test_sign_out_empties_the_messages(operator: Operator, page: Page, stub: Stub) -> None:
    stub.once("POST", ".*/disable", Answer(503, {}))
    operator.flip("docs-site")
    page.wait("document.querySelector('.toast.is-failure')")
    operator.flip("platform-repos")
    page.wait_text("platform-repos is off.")
    assert len(operator.toasts()) == 2
    page.click("Sign out")
    page.wait("document.querySelector('.sign-in')")
    assert page.js("document.querySelector('#toasts').childElementCount") == 0


def test_the_sign_in_dialog_opens_again_when_the_browser_closes_it(
    operator: Operator, page: Page, stub: Stub
) -> None:
    stub.once("POST", ".*", Answer(401, {}))
    operator.flip("docs-site")
    page.wait("document.querySelector('dialog .sign-in')")
    assert not page.js(
        "(() => { const d = document.querySelector('dialog'); d.close(); return d.open; })()"
    )
    page.wait("document.querySelector('dialog').open")
    assert page.js("document.querySelector('dialog').matches(':modal')")
    operator.sign_in()
    page.quiet()
    assert not page.js("!!document.querySelector('dialog')")


def test_the_token_is_nowhere_right_after_the_sign_in(
    page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """Before any navigation, which would replace the history entry and its state."""
    stub.token = CANARY
    Operator(page, stub, fake).sign_in()
    assert page.js("history.state") is None
    assert CANARY not in everywhere(page)


def test_no_request_carries_a_cookie_or_a_referer_or_uses_the_cache(
    monkeypatch: pytest.MonkeyPatch, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """The page asks for that itself: here the server's own policy does not."""
    monkeypatch.delitem(HEADERS, "Referrer-Policy")
    monkeypatch.setitem(HEADERS, "Cache-Control", "private, max-age=600")
    page.js("(() => { window.before = true; })()")
    page.open()
    assert page.js("window.before === undefined")
    page.js("(() => { document.cookie = 'synthetic=1; path=/'; })()")
    assert page.js("document.cookie") == "synthetic=1"
    page.js(RECORD_REQUESTS)
    operator = Operator(page, stub, fake)
    operator.sign_in()
    row = fake.row("team-share")
    operator.detail(row)
    operator.sources()
    operator.detail(row)
    page.click("Sync now")
    page.wait_text("is queued")
    page.js("document.querySelector('.hold').click()")
    page.click("Remove team-share", "button")
    page.wait_text("team-share is removed.")
    # The page counts a request before it sends it, so one may be on its way (M12-83): wait until
    # both sides agree. Past the limit, the comparison below is red as it is.
    deadline = time.monotonic() + LIMIT
    while len(page.js("window.asked")) != len(stub.lines()) and time.monotonic() < deadline:
        time.sleep(0.01)
    # Each read reached the server, although an answer of ten minutes' life was there.
    assert stub.lines().count(f"GET api/sources/{row.id}") == 2
    assert stub.lines().count("GET api/sources") >= 3
    for request in stub.requests:
        assert "cookie" not in request.headers, request.line
        assert "referer" not in request.headers, request.line
    asked = page.js("window.asked")
    assert {each.pop("method") for each in asked} == {"GET", "POST", "DELETE"}
    assert len(asked) == len(stub.requests)
    assert all(
        each
        == {
            "credentials": "omit",
            "cache": "no-store",
            "referrerPolicy": "no-referrer",
            "redirect": "error",
        }
        for each in asked
    )
