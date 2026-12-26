"""What the page says when a request does not succeed (criterion 12)."""

from __future__ import annotations

import pytest

from tests.console.contract_check import CODES, FIELDS
from tests.console.fake import FakeConsole
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Answer, Stub, refusal
from tests.console.test_form import CHANGED, press

LABELS = {
    "name": "Name",
    "connector_type": "Type",
    "schedule": "Sync schedule",
    "reconcile_schedule": "Reconcile schedule",
    "settings": "Settings",
    "references": "Settings",
}
OWN = {
    "403": (Answer(403, b""), "This token is valid but its identity is not an enabled operator."),
    "500-html": (Answer(500, b"<h1>x</h1>"), "The server had an error."),
    "503-text": (Answer(503, b"busy"), "The service is not ready."),
    "empty": (Answer(200, b""), "The server's answer could not be read."),
    "not-json": (Answer(200, b"{"), "The server's answer could not be read."),
    "no-source": (Answer(200, {"source": None}), "The server's answer could not be read."),
    "400": (
        refusal(400, "invalid", "not a text of the contract"),
        "The server refused the request.",
    ),
    "odd-code": (refusal(409, "other", "not a text of the contract"), "The server refused the"),
    "code-of-503": (refusal(503, "changed", "not a text"), "The service is not ready."),
    "no-text": (Answer(422, {"error": {"code": "invalid", "message": 5}}), "The server refused"),
    "list": (Answer(422, []), "The server refused the request."),
}


@pytest.mark.parametrize(
    ("status", "code"), [(status, code) for status, codes in CODES.items() for code in codes]
)
def test_the_servers_text_for_each_code(
    status: int, code: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    operator.edit(fake.row("platform-repos"))
    page.fill("Sync schedule", "3 3 * * *")
    stub.once("PUT", ".*", refusal(status, code, f"Fixed text for {code}."))
    press(operator)
    page.wait("document.querySelector('.toast.is-failure[role=alert]')")
    told = CHANGED if code == "changed" else f"Fixed text for {code}."
    assert operator.toasts() == [told]
    assert page.value("Sync schedule") == "3 3 * * *"
    assert page.exists("button", "Load the current settings") is (code == "changed")
    page.click("Dismiss")
    page.wait("document.querySelector('#toasts').childElementCount === 0")


@pytest.mark.parametrize("name", list(OWN))
def test_the_pages_own_text_for_anything_else(
    name: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    answer, text = OWN[name]
    operator.edit(fake.row("platform-repos"))
    page.fill("Sync schedule", "3 3 * * *")
    stub.once("PUT", ".*", answer)
    press(operator)
    page.wait("document.querySelector('.toast.is-failure')")
    (shown,) = operator.toasts()
    assert shown.startswith(text)
    assert "not a text" not in page.visible_text()


@pytest.mark.parametrize("field", [field for field in FIELDS if field != "value"])
def test_a_refusal_shows_at_its_field(
    field: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    operator.edit(fake.row("platform-repos"))
    page.fill("Sync schedule", "3 3 * * *")
    stub.once("PUT", ".*", refusal(422, "invalid", "Refused for a reason.", field))
    press(operator)
    page.wait("document.querySelector('.field-error:not([hidden])')")
    assert page.texts(".field-error") == ["Refused for a reason."]
    focused = page.js(
        "(e => [e.labels[0].textContent, e.getAttribute('aria-invalid'), "
        "document.getElementById(e.getAttribute('aria-describedby').split(' ')[0]).textContent])"
        "(document.activeElement)"
    )
    assert focused == [LABELS[field], "true", "Refused for a reason."]
    if field not in ("name", "connector_type"):
        page.fill(LABELS[field], "1")
        assert page.texts(".field-error") == []


def test_a_timeout(page: Page, stub: Stub, fake: FakeConsole) -> None:
    """A write waits 60 seconds, the connection test 150; the clock is not waited for."""
    page.js(
        "(() => { const real = window.setTimeout; window.limits = [];"
        " window.setTimeout = (run, ms, ...rest) => { if (ms === 60000 || ms === 150000)"
        " { window.limits.push([ms, run]); return 0; } return real(run, ms, ...rest); }; })()"
    )
    operator = Operator(page, stub, fake)
    operator.sign_in()
    operator.detail(fake.row("team-share"))
    for text, path, limit in (
        ("Sync now", ".*/sync", 60000),
        ("Test connection", ".*/test", 150000),
    ):
        gate = stub.hold("POST", path)
        page.click(text)
        gate.wait_arrived()
        assert page.js("window.limits.at(-1)[0]") == limit
        page.js("window.limits.at(-1)[1]()")
        page.wait(
            "[...document.querySelectorAll('.toast-text')].filter(e => e.textContent"
            ".startsWith('No answer came in time.')).length === $0",
            1 if limit == 60000 else 2,
        )
        gate.release()
    operator.idle()


def test_a_401_in_an_edit_keeps_the_text(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    operator.edit(fake.row("platform-repos"))
    page.fill("Sync schedule", "3 3 * * *")
    page.fill("Settings", '{"half": ')
    page.fill("Settings", '{"half": 1}')
    stub.once("PUT", ".*", Answer(401, {}))
    operator.press_main()
    page.wait("document.querySelector('dialog .sign-in')")
    operator.sign_in()
    assert page.value("Sync schedule") == "3 3 * * *"
    assert page.value("Settings") == '{"half": 1}'
    press(operator)
    page.wait_text("platform-repos is saved.")


def test_the_message_stack(operator: Operator, page: Page, stub: Stub, fake: FakeConsole) -> None:
    """A success leaves after six seconds, a failure stays; time stops under the pointer."""
    page.js(
        "(() => { const real = window.setInterval; window.clocks = [];"
        " window.setInterval = (run, ms) => { if (ms === 250) { window.clocks.push(run);"
        " return 0; } return real(run, ms); }; })()"
    )
    operator.detail(fake.row("team-share"))
    for _ in range(4):
        page.click(None, ".switch")
        operator.idle()
    stub.once("POST", ".*/sync", Answer(503, {}))
    page.click("Sync now")
    page.wait("document.querySelector('.toast.is-failure')")
    page.click("Sync now")
    page.wait_text("is queued")
    page.quiet()
    assert page.js("document.querySelector('#toasts').childElementCount") == 6
    shown = page.js(
        "[...document.querySelectorAll('.toast')].map(e => getComputedStyle(e).visibility)"
    )
    assert shown == ["visible"] * 3 + ["hidden"] * 3
    beat = "window.clocks.forEach((run) => { for (let i = 0; i < $0; i += 1) run(); })"
    page.focus(".dismiss")
    page.js(beat, 100)
    page.quiet()
    assert page.js("document.querySelector('#toasts').childElementCount") == 6
    page.js("document.activeElement.blur()")
    page.js(beat, 23)
    assert not page.js("!!document.querySelector('.is-leaving')")
    page.js(beat, 1)
    page.wait("document.querySelector('#toasts').childElementCount === 1")
    assert operator.toasts() == ["The service is not ready. Try again in a moment."]
