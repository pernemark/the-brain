"""A tab that is shown again reads at once (``docs/work/M13-40.md`` decision 6 and criterion 8),
under the conditions of the reading every 30 seconds. No timer runs in these tests but the one that
``tick`` fires, and nothing is waited for in seconds."""

from __future__ import annotations

import pytest

from tests.console.fake_requests import RequestConsole
from tests.console.operator import COUNT
from tests.console.page import Page
from tests.console.request_page.reader import Reader
from tests.console.review_support import draft, opened
from tests.console.stub import Stub

HIDDEN = "Object.defineProperty(document, 'hidden', { value: true, configurable: true })"
SHOWN = "void document.dispatchEvent(new Event('visibilitychange'))"


@pytest.fixture
def reads(reader: Reader, stub: Stub, fake: RequestConsole) -> dict[str, tuple[str, str]]:
    """Each view that is read again: its address, and the request for it."""
    row, asked = fake.row("eng-wiki"), fake.ask()
    return {
        "list": ("#/none-such", "GET api/sources"),
        "detail": (f"#/sources/{row.id}", f"GET api/sources/{row.id}"),
        "requests": ("#/requests", "GET api/requests?state=waiting&limit=50"),
        "request": (f"#/requests/{asked.number}", f"GET api/requests/{asked.number}"),
    }


@pytest.mark.parametrize("view", ["list", "detail", "requests", "request"])
def test_a_tab_that_is_shown_again_reads_at_once_and_once(
    view: str, reads: dict[str, tuple[str, str]], reader: Reader, page: Page, stub: Stub
) -> None:
    place, line = reads[view]
    reader.go(place)
    if view == "list":
        reader.sources()
    page.js(HIDDEN)
    stub.forget()
    page.js(SHOWN)  # it is hidden now
    page.quiet()
    assert stub.lines() == []
    page.js("delete document.hidden")
    page.js(SHOWN)
    page.quiet()
    assert sorted(each for each in stub.lines() if each != COUNT) == [line]


def test_it_reads_nothing_while_something_is_open(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    row = draft(fake)
    reader.sources_again()

    def quiet() -> None:
        stub.forget()
        page.js(SHOWN)
        page.quiet()
        assert [each for each in stub.lines() if each != COUNT] == []

    reader.flip(row.name)  # a dialog
    opened(page)
    quiet()
    page.click("Cancel", "button")
    page.wait("!document.querySelector('dialog')")
    gate = stub.hold("POST", ".*/disable")  # a request that is under way
    reader.flip("docs-site")
    gate.wait_arrived()
    quiet()
    gate.release()
    page.wait_text("docs-site is off.")
    reader.edit(fake.row("eng-wiki"))  # typed text
    page.fill("Access token", "typed")
    quiet()
    assert page.value("Access token") == "typed"
