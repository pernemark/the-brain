"""An error of the page itself is no message, and a switch answered late breaks nothing
(``docs/work/M13-12.md`` criteria 1 and 2)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.console.fake import FakeConsole
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Request, Stub

FAULT = "synthetic fault"
# The next use of the property `$1` of the element `$0` throws, once.
BREAK = """
(() => { const e = document.querySelector($0);
  const fail = () => { delete e[$1]; throw new TypeError($2); };
  Object.defineProperty(e, $1, { configurable: true, get: fail, set: fail }); })()
"""
SYNC, TEST = ".status-card .actions .primary", ".status-card .actions button.secondary"


def uncaught(operator: Operator) -> None:
    """The browser reports the fault, once, and the page says nothing about it."""
    page = operator.page
    page.quiet()
    assert len(page.errors) == 1, page.errors
    assert page.errors[0].startswith("uncaught: ")
    assert FAULT in page.errors[0]
    assert operator.toasts() == []
    assert FAULT not in page.visible_text()
    assert not page.js("!!document.querySelector('[aria-busy=true]')")
    page.errors.clear()


def ask_removal(page: Page) -> None:
    page.js("document.querySelector('.hold').click()")
    page.click("Remove team-share", "button")


@pytest.fixture
def detail(operator: Operator, page: Page, fake: FakeConsole) -> Iterator[Operator]:
    page.expect_errors = True
    operator.detail(fake.row("team-share"))
    yield operator
    assert page.errors == []  # nothing but the fault, which `uncaught` took


def test_a_fault_while_switching(detail: Operator, page: Page, stub: Stub) -> None:
    gate = stub.hold("POST", ".*/disable")
    page.click(None, ".switch")
    gate.wait_arrived()
    page.js(BREAK, ".status-card .sync-line", "textContent", FAULT)
    gate.release()
    uncaught(detail)
    detail.page.tick()
    page.wait("document.querySelector('.switch-state').textContent === 'Off'")
    page.click(None, ".switch")
    page.wait_text("team-share is on.")


def test_a_fault_while_switching_in_the_list(operator: Operator, page: Page, stub: Stub) -> None:
    page.expect_errors = True
    gate = stub.hold("POST", ".*/disable")
    operator.flip("docs-site")
    gate.wait_arrived()
    page.js(BREAK, ".t-flip .sync-line", "textContent", FAULT)
    gate.release()
    uncaught(operator)
    page.tick()
    page.wait("document.querySelector('.t-flip .switch-state').textContent === 'Off'")
    operator.flip("docs-site")
    page.wait_text("docs-site is on.")
    assert page.errors == []


def test_a_fault_while_a_sync_is_queued(detail: Operator, page: Page, stub: Stub) -> None:
    gate = stub.hold("POST", ".*/sync")
    page.click("Sync now")
    gate.wait_arrived()
    page.js(BREAK, SYNC, "textContent", FAULT)
    gate.release()
    uncaught(detail)
    page.click("Sync now")
    page.wait_text("A sync of team-share is queued.")


@pytest.mark.parametrize("when", ["start", "answer"])
def test_a_fault_during_a_test(when: str, detail: Operator, page: Page, stub: Stub) -> None:
    if when == "start":
        page.js(BREAK, ".report", "className", FAULT)
        page.click("Test connection")
    else:
        gate = stub.hold("POST", ".*/test")
        page.click("Test connection")
        gate.wait_arrived()
        page.js(BREAK, ".report", "className", FAULT)
        gate.release()
    uncaught(detail)
    assert page.text(".report") == ""
    page.click("Test connection")
    page.wait_text("Test passed")


def test_a_fault_during_a_removal(
    detail: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """On the hold, and then on "Delete it again" of the removed view."""
    fake.row("team-share").credentials_left = True
    gate = stub.hold("DELETE", ".*")
    ask_removal(page)
    gate.wait_arrived()
    page.js(BREAK, "#band h1", "textContent", FAULT)
    gate.release()
    uncaught(detail)
    ask_removal(page)
    page.wait("document.querySelector('.toast.is-failure')")
    page.js("document.querySelector('.dismiss').click()")  # it is still flying in
    assert detail.toasts() == []
    gate = stub.hold("DELETE", ".*")
    page.click("Delete it again")
    gate.wait_arrived()
    page.js(BREAK, "#band h1", "textContent", FAULT)
    gate.release()
    uncaught(detail)
    page.click("Delete it again")
    page.wait("document.querySelector('.toast.is-failure')")


def test_a_switch_answered_after_a_removal(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """The removal left a credential, so the view stays and shows the removed source."""
    row = fake.row("team-share")
    row.credentials_left = True
    operator.detail(row)
    off = fake(Request("POST", f"api/sources/{row.id}/disable", {}, b""))
    row.state = "on"
    gate = stub.hold("POST", ".*/disable", off)  # true before the removal
    page.click(None, ".switch")
    gate.wait_arrived()
    ask_removal(page)
    page.wait_text("A stored credential could not be deleted.")
    before = page.js("document.querySelector('#app').innerHTML")
    gate.release()
    page.wait_text("team-share is off.")
    page.quiet()
    assert page.js("document.querySelector('#app').innerHTML") == before
    assert sorted(operator.toasts()) == [
        "team-share is off. Its content is hidden now.",
        "team-share is removed, but a stored credential could not be deleted.",
    ]
    # The removed view still works on the removed source.
    row.credentials_left = False
    page.click("Delete it again")
    page.wait_text("The stored credential of team-share is deleted.")
