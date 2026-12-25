"""The entry "Requests" with the number that wait (criterion 2)."""

from __future__ import annotations

import pytest

from tests.console.fake_requests import RequestConsole
from tests.console.operator import COUNT
from tests.console.page import Page
from tests.console.request_page.reader import ENTRY, Reader
from tests.console.stub import Answer, Stub

ABSENT = Answer(404, {"detail": "Not Found"})
QUERY = r"api/requests\?state=waiting&limit=1"


def test_the_number_after_the_sign_in_and_after_a_refresh_in_each_view(
    page: Page, stub: Stub, fake: RequestConsole
) -> None:
    fake.ask()
    fake.ask().moved("queued")
    held = stub.hold("GET", QUERY)
    reader = Reader(page, stub, fake)
    reader.sign_in()
    held.wait_arrived()
    assert reader.entry() is None  # nothing is known yet
    held.release()
    page.wait_text("Requests (1)")
    share = fake.row("team-share")
    views = ["#/", f"#/sources/{share.id}", f"#/sources/{share.id}/edit", "#/add"]
    for number, view in enumerate([*views, "#/requests", "#/requests/42"], start=2):
        reader.go(view)
        assert reader.entry() == f"Requests ({number - 1})", view
        before = page.js("document.querySelector('#main').textContent")
        toasts, focus = reader.toasts(), page.js("document.activeElement.tagName")
        fake.ask()
        stub.forget()
        reader.refresh()
        page.wait_text(f"Requests ({number})")
        assert stub.lines().count(COUNT) == 1
        assert page.js("location.hash") == view
        assert (reader.toasts(), page.js("document.activeElement.tagName")) == (toasts, focus)
        if view in views:  # nothing else changes on the page
            assert page.js("document.querySelector('#main').textContent") == before
    fake.asked.clear()
    reader.refresh()
    page.wait_text("Requests (0)")
    page.click("Requests (0)", "a")
    page.wait("location.hash === '#/requests'")


def test_a_deployment_without_requests(page: Page, stub: Stub, fake: RequestConsole) -> None:
    stub.once("GET", QUERY, ABSENT)
    reader = Reader(page, stub, fake)
    reader.sign_in()
    page.quiet()
    assert reader.entry() is None
    stub.forget()
    for view in ("#/requests", "#/requests/42", "#/add"):
        reader.go(view)
        reader.refresh()
        assert page.js("document.title") == (
            "Add a source · The Brain" if view == "#/add" else "Sources · The Brain"
        )
    assert reader.entry() is None
    assert not [line for line in stub.lines() if line.startswith("GET api/requests")]
    # The next sign-in asks again: over the view that is open, and from the beginning.
    stub.once("GET", "api/sources", Answer(401, {}))
    reader.sources()
    page.fill("Operator token", stub.token)
    page.click("Sign in", "button")
    page.wait_text("Requests (0)")
    stub.once("GET", QUERY, ABSENT)
    reader.refresh()
    assert reader.entry() is None
    page.click("Sign out")
    reader.sign_in()
    page.wait_text("Requests (0)")


@pytest.mark.parametrize("view", ["#/requests", "#/requests/42"])
def test_an_address_of_a_request_where_there_are_none(
    view: str, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """The view asks before it is known: it gives way to the sources, whichever answer is first."""
    for first in (QUERY, view.removeprefix("#/requests").join(["api/requests", ".*"])):
        held = stub.hold("GET", first, ABSENT)
        stub.once("GET", "api/requests.*", ABSENT)
        page.js("void (location.hash = $0)", view)
        reader = Reader(page, stub, fake)
        page.fill("Operator token", stub.token)
        page.click("Sign in", "button")
        held.wait_arrived()
        page.wait("document.title === 'Sources · The Brain'")
        held.release()
        page.quiet()
        reader.settled()
        assert page.texts(".source-name")
        assert reader.entry() is None
        assert reader.toasts() == []
        page.click("Sign out")
        page.wait("document.querySelector('.sign-in')")


def test_a_number_that_comes_after_the_routes_were_not_there(
    page: Page, stub: Stub, fake: RequestConsole
) -> None:
    reader = Reader(page, stub, fake)
    reader.sign_in()
    page.wait_text("Requests (0)")
    held = stub.hold("GET", QUERY)
    page.tick()
    held.wait_arrived()
    stub.once("GET", "api/requests/42", ABSENT)
    page.js("void (location.hash = '#/requests/42')")
    page.wait("document.title === 'Sources · The Brain'")
    held.release()
    page.quiet()
    assert reader.entry() is None


def test_without_an_answer_there_is_no_number(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    for answer in (
        Answer(503, {}),
        Answer(drop=True),
        Answer(200, {"now": fake.now, "requests": [], "next": None, "waiting": "1"}),
    ):
        fake.ask()
        reader.refresh()
        page.wait_text(f"Requests ({len(fake.asked)})")
        stub.once("GET", QUERY, answer)
        reader.refresh()
        page.wait("document.querySelector($0).textContent === 'Requests'", ENTRY)
    assert reader.toasts() == []
    # The first answer of all is such a failure: the entry is there all the same.
    page.click("Sign out")
    stub.once("GET", QUERY, Answer(503, {}))
    reader.sign_in()
    page.wait("document.querySelector($0)?.checkVisibility()", ENTRY)
    assert reader.entry() == "Requests"


def test_a_number_that_is_slow_holds_nothing_up(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """While the number is asked for the views are still refreshed, and it is asked for once."""
    page.wait_text("Requests (0)")
    held = stub.hold("GET", QUERY)
    page.tick()
    held.wait_arrived()
    page.quiet()
    stub.forget()
    reader.refresh()
    assert stub.lines() == ["GET api/sources"]
    held.release()
    page.quiet()
    # Nobody sees it: nothing is asked for.
    page.js("Object.defineProperty(document, 'hidden', { value: true, configurable: true })")
    stub.forget()
    reader.refresh()
    assert stub.lines() == []


def test_nothing_is_asked_while_a_write_is_under_way(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """A 401 to the number ends the session, and the answer to the write would be lost with it."""
    row = fake.row("issue-tracker")
    row.state = "on"
    reader.go(f"#/sources/{row.id}")
    held = stub.hold("POST", f"api/sources/{row.id}/sync")
    page.click("Sync now", "button")
    held.wait_arrived()
    stub.forget()
    page.tick()
    page.quiet()
    assert stub.lines() == []
    held.release()
    page.wait_text("A sync of issue-tracker is queued.")
    reader.refresh()
    assert COUNT in stub.lines()


def test_the_end_of_the_session_takes_the_number_away(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    fake.ask()
    reader.refresh()
    page.wait_text("Requests (1)")
    held = stub.hold("GET", QUERY)
    stub.once("GET", "api/sources", Answer(401, {}))
    page.tick()
    page.wait("document.querySelector('dialog')?.open")
    assert page.text(ENTRY) == "Requests"
    held.release()
    page.quiet()
    assert page.text(ENTRY) == "Requests"
    page.fill("Operator token", stub.token)
    page.click("Sign in", "button")
    page.wait_text("Requests (1)")
    page.click("Sign out")
    assert reader.entry() is None
