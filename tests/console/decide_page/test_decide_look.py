"""The end of the view by the keyboard, for a screen reader, its contrast and its width (criterion
12)."""

from __future__ import annotations

import pytest

from tests.console.decide_page.decider import (
    CARD,
    CHANGED,
    CLEARED,
    CONFIRM,
    ERROR_WAITS,
    LINE,
    REJECT,
    WHY,
    Decider,
    steps,
    two,
)
from tests.console.decide_page.test_answers import TOLD
from tests.console.decide_page.test_offer import ready
from tests.console.fake_requests import RequestConsole
from tests.console.page import Page
from tests.console.request_page.reader import NOTICE, SHOW_NOW
from tests.console.request_page.test_requests_look import CONTROLS
from tests.console.stub import Answer, Stub
from tests.console.test_look import COLOURS, low_contrast

FOCUS = "document.activeElement === document.querySelector($0)"
STORE = ".request-fields .primary"
CHOSEN = "Whoever wrote the settings chose this name. Never enter the token of this console."
ALOUD = "A screen reader may read this value aloud."
OTHER = "The state of this request has changed."


def tab_to(page: Page, selector: str) -> None:
    """Tab until this has the focus, with a ring."""
    for _ in range(40):
        page.key("Tab")
        if page.js(FOCUS, selector):
            assert page.js("getComputedStyle(document.activeElement).outlineStyle !== 'none'")
            return
    raise AssertionError(f"no Tab reaches {selector}")


def test_all_of_it_by_the_keyboard(person: Decider, page: Page, fake: RequestConsole) -> None:
    """From the heading to the end, and each act is told once."""
    fake.row("issue-tracker").settings = two()
    person.shows(fake.ask(steps=steps("key", "token")))
    page.js(TOLD, LINE)
    fields = [f".request-fields .field:nth-child({n}) .secret" for n in (1, 2)]
    for field, value in zip(fields, ("one", "two"), strict=True):
        tab_to(page, field)
        page.call("Input.insertText", {"text": value})
    tab_to(page, STORE)
    page.key("Enter")
    person.says("Credentials 1 and 2 of 2 are stored.")
    assert page.js(FOCUS, LINE)
    person.pass_()
    page.key("Tab")
    assert page.js(FOCUS, REJECT)  # "Reject" comes first
    page.key("Tab")
    assert page.js(FOCUS, CONFIRM)
    page.key(" ")
    person.says("Request 42 is confirmed.")
    assert page.js(FOCUS, LINE)
    assert page.js("window.told.filter(e => e !== '')") == [
        "Credentials 1 and 2 of 2 are stored.",
        "Request 42 is confirmed.",
    ]


def test_what_a_screen_reader_has(person: Decider, page: Page, fake: RequestConsole) -> None:
    row = fake.row("issue-tracker")
    row.settings, row.stored = two(), {"console:key"}
    person.request(fake.ask(steps=steps("key", "token")))
    tree = page.tree()
    fields = {n["name"]: n["description"] for n in tree if n["role"] == "textbox"}
    earlier = "Stored earlier. Nobody has approved it for these settings"
    assert set(fields) == {"Credential 1 of 2", "Credential 2 of 2"}
    for text in fields.values():
        assert CHOSEN in text
        assert ALOUD in text
    assert (
        "Stored on 22 December 2026, 14:35 UTC. Enter a value to replace it."
        in fields["Credential 1 of 2"]
    )
    assert "Nothing is stored yet. Enter the value." in fields["Credential 2 of 2"]
    assert earlier in page.text(".request-fields")
    buttons = {n["name"]: n for n in tree if n["role"] == "button"}
    assert buttons["Reject request 42"]["disabled"] is True  # in the first second
    assert "Confirm request 42" not in buttons
    person.pass_()
    buttons = {n["name"]: n for n in page.tree() if n["role"] == "button"}
    assert not buttons["Reject request 42"].get("disabled")


@pytest.mark.parametrize("button", [REJECT, CONFIRM])
def test_the_focus_while_something_is_sent(
    button: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    person.shows(ready(fake))
    gate = stub.hold("POST", ".*", Answer(503, {}))
    page.focus(button)
    page.key("Enter")
    gate.wait_arrived()
    assert page.js(FOCUS, button)
    assert page.js("document.querySelector('.secret').readOnly")
    gate.release()
    person.says(ERROR_WAITS)
    assert page.js(FOCUS, button)
    person.pass_()
    assert page.js(FOCUS, button)
    page.key("Enter")
    person.says(f"Request 42 is {'rejected' if button == REJECT else 'confirmed'}.")
    assert page.js(FOCUS, LINE)  # what had it is gone


def test_the_focus_when_a_reading_takes_what_had_it(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    """To the line that says so; else it stays."""
    row = fake.row("issue-tracker")
    for case, focused, target in (
        ("outdated", ".secret", WHY),
        ("outdated", CONFIRM, WHY),
        ("outdated", REJECT, REJECT),
        ("another state", ".secret", NOTICE),
        ("another state", CONFIRM, NOTICE),
        ("another state", REJECT, NOTICE),
        ("another state", ".settings-text", "h1"),
        ("nothing", ".secret", ".secret"),
        ("nothing", CONFIRM, CONFIRM),
    ):
        fake.begin((case, focused))
        row = fake.row("issue-tracker")
        asked = ready(fake)
        person.shows(asked)
        page.focus(focused)
        if case == "outdated":
            row.schedule = "9 * * * *"
        elif case == "another state":
            asked.moved("withdrawn", None)
        person.refresh()
        assert page.js(FOCUS, target), (case, focused)
        assert page.text(target) == {WHY: CHANGED, NOTICE: OTHER}.get(target, page.text(target))
    # "Show it as it is now" puts it on the heading, as before.
    asked = ready(fake)
    person.shows(asked)
    asked.asked_at = "2026-12-22T14:00:01Z"
    person.refresh()
    page.focus("button", SHOW_NOW)
    page.key("Enter")
    page.wait("document.querySelector($0).textContent === ''", NOTICE)
    assert page.js(FOCUS, "h1")


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_contrast_and_width(
    dark: bool, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    page.media(dark=dark, reduced=True)
    row = fake.row("issue-tracker")
    row.unconfirmed, row.stored = True, {"console:key", "console:token"}
    row.settings = two()
    asked = fake.ask(steps=steps("key", "token"))

    def looks(state: str) -> None:
        for width in (320, 360, 768, 1280):
            page.size(width, 900)
            if width != 320:
                assert page.js("(e => e.scrollWidth === e.clientWidth && e.clientWidth <= $0)"
                               "(document.documentElement)", width), (state, width)  # fmt: skip
            small = page.js(f"{CONTROLS}.filter(e => e.closest('.decide')"
                            " && e.offsetHeight < 44).map(e => e.outerHTML)")  # fmt: skip
            assert small == [], (state, width)
        assert len(page.js(COLOURS)) > 3
        assert low_contrast(page) == [], state

    person.shows(asked)
    assert page.exists(f"{CARD} .is-alarm")
    looks("to be held")
    wide = page.js("document.querySelector('.content').offsetWidth")
    person.type("one", 1, 2)
    person.type("two", 2, 2)
    stub.once("PUT", ".*/token", Answer(503, {}))
    stub.once("GET", "api/requests/42", Answer(503, {}))
    person.store()
    person.says(
        "Credential 1 of 2 is stored. Credential 2 of 2: The server had an error. The value may "
        "have been stored. The request could not be read again."
    )
    looks("not read")
    page.click("Read again", "button")
    page.wait("!document.querySelector('.decide [aria-busy=true]')")
    person.type("two", 2, 2)
    row.schedule = "9 * * * *"
    person.refresh()
    assert page.text(".request-fields") == CLEARED
    looks("outdated")
    # As wide with the fields as without.
    asked.moved("queued")
    person.refresh()
    assert page.js("document.querySelector('.content').offsetWidth") == wide
