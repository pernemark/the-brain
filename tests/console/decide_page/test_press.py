"""What counts as an act of a person: "Store" is none that lets something happen (criterion 5), the
second in which nothing can be pressed (criterion 8), and what is confirmed by a click and what by
holding (criterion 9)."""

from __future__ import annotations

from typing import Any

import pytest

from brain.core.operator_request_policy import ACTIONS, MCP, plan
from tests.console.decide_page.decider import (
    CARD,
    CONFIRM,
    HOLD,
    MISSING,
    REJECT,
    Decider,
    steps,
    two,
)
from tests.console.decide_page.test_offer import ready
from tests.console.decide_page.test_screen import ALL, ONE, show_now
from tests.console.fake_requests import APPROVE, ENABLE, SET_UP, TEST, Asked, RequestConsole
from tests.console.page import Page
from tests.console.request_page.test_request import ask_draft
from tests.console.review_support import WIKI, used, user
from tests.console.stub import Answer, Stub

ELSEWHERE = (
    "One of these credentials may go to an address that nobody has approved it for. Look at "
    "'Credentials' above before you confirm."
)
FIRST = "A credential of this deployment would be used that no other source uses."
IN_YOUR_NAME = (
    "Once you confirm, it is carried out in your name, also when the client that asked is switched "
    "off meanwhile."
)
HOW = "To confirm, hold the button until it is full."
LIKE_A_READER = "document.querySelector($0).click()"  # a click without a pointer or a key


def lines(page: Page) -> list[str]:
    """The sentences of the card, before the row of its buttons."""
    return page.texts(f"{CARD} > div:not(.actions) > p")


# --- "Store" --------------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["enter", "click", "two clicks"])
def test_storing_confirms_nothing(
    how: str, person: Decider, page: Page, fake: RequestConsole
) -> None:
    person.shows(fake.ask())
    person.type("s3cret")
    if how == "enter":
        page.key("Enter")
        page.quiet()
        assert person.sent() == []  # it is a line break in the value
        assert person.typed() == ["s3cret\n"]
    person.store()
    if how == "two clicks":
        page.js("document.querySelector('.request-fields .primary').click()")
    person.says("The credential is stored.")
    person.pass_()
    assert person.verbs() == ["PUT credentials/token"]
    assert person.offered() == ALL


def test_an_empty_field_is_not_sent(person: Decider, page: Page, fake: RequestConsole) -> None:
    fake.row("issue-tracker").settings = two()
    person.shows(fake.ask(steps=steps("key", "token")))
    person.store()
    assert page.texts(".request-fields .field-error") == ["Enter a value."]
    assert page.js("document.activeElement === document.querySelector('.secret')")
    assert person.sent() == []
    person.type("two", 2, 2)
    person.store()
    person.says("Credential 2 of 2 is stored.")
    assert person.verbs() == ["PUT credentials/token"]
    assert person.offered()["why"] == MISSING


def test_what_this_view_stored_itself(person: Decider, page: Page, fake: RequestConsole) -> None:
    """Without a warning while its settings are on the screen, and with one in another view."""
    asked, row = fake.ask(), fake.row("issue-tracker")
    person.shows(asked)
    person.type("s3cret")
    person.store()
    person.says("The credential is stored.")
    own = "Stored just now, for these settings."
    unknown = "Stored earlier. Nobody has approved it for these settings"
    parts = (".request-fields", ".content")  # at the field, and among what is known of it
    for part in parts:
        assert own in page.text(part)
        assert unknown not in page.text(part)
    assert ELSEWHERE not in person.decision()
    # Somebody else stores another one: it is not this one any more.
    asked.stored_at = "2026-12-22T15:00:00Z"
    person.refresh()
    show_now(person)
    for part in parts:
        assert unknown in page.text(part)
    asked.stored_at = "2026-12-22T13:00:00Z"
    person.refresh()
    show_now(person)
    assert own in page.text(".content")
    # Other settings.
    row.settings = {**row.settings, "note": "another"}
    asked.digest = row.digest
    person.refresh()
    show_now(person)
    for part in parts:
        assert own not in page.text(part)
        assert unknown in page.text(part)
    assert lines(page)[-2:] == [ELSEWHERE, HOW]
    # And the first ones again, in a view that is opened anew.
    del row.settings["note"]
    asked.digest = row.digest
    person.shows(asked)
    for part in parts:
        assert own not in page.text(part)
        assert unknown in page.text(part)


# --- the second -----------------------------------------------------------------------------------


def test_a_double_click_in_the_list(person: Decider, page: Page, fake: RequestConsole) -> None:
    """ "Confirm" stands where the second click goes."""
    ready(fake)
    person.shows(42)
    x, _ = page.point(CONFIRM)
    person.requests_list()
    y = page.js("(r => r.y + r.height / 2)(document.querySelector($0).getBoundingClientRect())",
                "#main a[href='#/requests/42']")  # fmt: skip

    def click() -> None:
        page.mouse("mousePressed", x, y)
        page.mouse("mouseReleased", x, y)

    page.mouse("mouseMoved", x, y)
    click()
    page.wait("document.querySelector($0)", CONFIRM)
    page.js("(() => { document.body.style.paddingBottom = '2000px'; const r ="
            " document.querySelector($0).getBoundingClientRect();"
            " window.scrollBy({ top: r.y + r.height / 2 - $1, behavior: 'instant' }); })()",
            CONFIRM, y)  # fmt: skip
    assert page.js("document.elementFromPoint($0, $1).closest($2) !== null", x, y, CONFIRM)
    click()
    person.pass_(999)
    click()
    page.quiet()
    assert person.sent() == []
    assert person.offered()["confirm"] == "off"
    person.pass_(1)
    click()
    person.says("Request 42 is confirmed.")
    assert person.verbs() == ["POST confirm"]


def _opened(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    person.request(asked)


def _shown_anew(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    person.shows(asked)
    asked.asked_at = "2026-12-22T14:00:01Z"
    person.refresh()
    person.pass_()
    show_now(person)


def _outdated(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    person.shows(asked)
    asked.asked_at = "2026-12-22T14:00:01Z"
    person.refresh()


def _after_an_act(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    person.shows(asked)
    person.stub.once("POST", ".*", Answer(503, {}))
    person.reject()
    person.says("The service is not ready. Try again in a moment.")


def _emptied(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    person.shows(asked)
    person.type("x")
    person.pass_()
    person.type("")


QUIET = {
    "opened": _opened,
    "shown as it is now": _shown_anew,
    "outdated": _outdated,
    "after an act": _after_an_act,
    "a field that was emptied": _emptied,
}


@pytest.mark.parametrize("after", QUIET)
def test_nothing_can_be_pressed_for_a_second(
    after: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    for held in (False, True):
        for button in (REJECT, CONFIRM):
            if after == "outdated" and button == CONFIRM:
                continue
            fake.begin((held, button))
            asked = ready(fake, since={} if held else {"console:token": "same"})
            QUIET[after](person, asked, fake)
            stub.forget()

            def nothing(button: str = button) -> None:
                x, y = page.point(button)
                page.mouse("mouseMoved", x, y)
                page.mouse("mousePressed", x, y)
                page.mouse("mouseReleased", x, y)
                page.focus(button)
                for key in ("Enter", " "):
                    page.key(key)
                page.js(LIKE_A_READER, button)
                page.quiet()
                assert not page.exists("dialog, .is-holding")
                assert person.sent() == []
                assert page.js("document.activeElement === document.querySelector($0)", button)
                assert page.js("document.querySelector($0).ariaDisabled", button) == "true"
                assert not page.js("document.querySelector($0).disabled", button)

            nothing()
            person.pass_(999)
            nothing()
            # A press that began in that second ends after it.
            x, y = page.point(button)
            page.mouse("mousePressed", x, y)
            page.focus(button)
            page.key(" ", up=False)
            person.pass_(1)
            page.key(" ", down=False)
            page.mouse("mouseReleased", x, y)
            person.pass_(1400)
            page.quiet()
            assert person.sent() == []
            assert page.js("document.querySelector($0).ariaDisabled", button) in (None, "false")
            if button == CONFIRM and held:
                person.hold()
            else:
                page.click(None, button)
            person.says(f"Request 42 is {'rejected' if button == REJECT else 'confirmed'}.")
            assert len(person.sent()) == 1


@pytest.mark.parametrize("held", [False, True], ids=["click", "hold"])
def test_a_key_that_is_held_down(
    held: bool, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """From "Store" until "Confirm" is offered, and pressed again."""
    asked = fake.ask(since={"console:token": "unknown" if held else "same"})
    person.shows(asked)
    person.type("s3cret")
    gate = stub.hold("PUT", ".*", Answer(200, {}) if held else None)
    if held:  # a value that was stored, without an answer that says so: it has to be held
        fake.row("issue-tracker").stored = {"console:token"}
    page.focus(".request-fields .primary")
    page.key("Enter", up=False)
    gate.wait_arrived()
    page.key("Enter", up=False, repeat=True)
    gate.release()
    person.says("No answer came. It still waits." if held else "The credential is stored.")
    assert page.js("document.activeElement.className") == "notice-text"
    person.pass_()
    assert person.offered()["confirm"] == "on"
    for _ in range(3):
        page.key("Enter", up=False, repeat=True)
    page.key("Enter")
    page.key("Enter")
    # The focus goes there by the person's own Tab, with the key still down.
    for button in (REJECT, CONFIRM):
        page.focus(button)
        for key in ("Enter", " "):
            for _ in range(3):
                page.key(key, up=False, repeat=True)
            person.pass_(1400)
            page.key(key, down=False)
    page.quiet()
    assert person.verbs() == ["PUT credentials/token"]
    assert not page.exists("dialog")
    assert page.exists(HOLD) is held
    assert asked.state == "waiting"


# --- by a click, or by holding --------------------------------------------------------------------

CLICKED = {"credentials", "approve", "test", "enable", "edit", "reinstate", "operator_add",
           "operator_enable", "rebuild_index"}  # fmt: skip
HELD = {"remove", "retire", "purge", "repair_content_store", "operator_disable"}
# The page does not have these yet. An item that builds one takes it out: the list only gets
# shorter.
NOT_BUILT = (CLICKED | HELD) - {"credentials", "approve", "test", "enable"}
WAYS = (
    "[...(await import('./static/request_actions.js')).ACTIONS]"
    ".map(([action, entry]) => [action, entry.confirm ?? null])"
)


def test_every_action_that_needs_a_person_has_a_way(person: Decider, page: Page) -> None:
    ways = dict(page.js(WAYS))
    needs = {action for action, entry in ACTIONS.items() if entry.person}
    # A test needs somebody while nobody has confirmed the settings.
    assert plan([{"action": "test"}], channel=MCP, unconfirmed=True).needs_person
    needs.add("test")
    assert needs == CLICKED | HELD
    assert needs - NOT_BUILT <= set(ways)
    assert not NOT_BUILT & set(ways)
    for action, way in ways.items():
        expected = "click" if action in CLICKED else "hold" if action in HELD else None
        assert way == expected, action


USES: dict[str, tuple[bool, list[str]]] = {
    "approved": (False, []),
    "known": (False, []),
    "first": (False, [FIRST]),
    "new": (True, [ELSEWHERE, HOW]),
    "changed": (True, [ELSEWHERE, HOW]),
}


def test_a_file_of_the_deployment(person: Decider, page: Page, fake: RequestConsole) -> None:
    does = "This lets the source use its credentials and switches it on."
    for use, (held, words) in USES.items():
        fake.begin(use)
        asked, row = ask_draft(fake)
        used(row, use, *([] if use == "first" else [user()]))
        person.shows(asked)
        assert page.exists(HOLD) is held, use
        assert lines(page) == [does, "It also confirms its settings.", IN_YOUR_NAME, *words], use
        if held:
            person.confirm()  # a click is not enough
            page.quiet()
            assert person.sent() == []
            person.hold(1399)
            page.quiet()
            assert person.sent() == []
            person.hold()
        else:
            person.confirm()
        person.says("Request 42 is confirmed.")
    # Without `approve` nothing that is not approved is ever sent.
    fake.begin("no approve")
    asked, row = ask_draft(fake, WIKI, steps=[TEST, ENABLE])
    used(row, "new", user())
    row.unconfirmed = False
    person.shows(asked)
    assert not page.exists(HOLD)
    assert lines(page) == ["This tests the connection and switches the source on.", IN_YOUR_NAME]


def test_a_credential_that_is_stored(person: Decider, page: Page, fake: RequestConsole) -> None:
    """For each `settings_since`, stored by this view and not."""
    for since in ("same", "changed", "unknown"):
        for own in (False, True):
            fake.begin((since, own))
            asked = ready(fake, since={"console:token": since})
            person.shows(asked)
            if own:
                person.type("s3cret")
                person.store()
                person.says("The credential is stored.")
                person.pass_()
            held = since != "same" and not own
            assert page.exists(HOLD) is held
            assert (ELSEWHERE in person.decision()) is held
            person.shows(asked)  # opened anew it is nobody's
            assert page.exists(HOLD) is (since != "same")
    fake.begin("no approve")
    fake.row("issue-tracker").stored = {"console:token"}
    person.shows(fake.ask(steps=[ENABLE], since={"console:token": "changed"}))
    assert not page.exists(HOLD)


SENTENCES: list[tuple[list[dict[str, Any]], str]] = [
    (SET_UP, "This enters the credentials, lets the source use them, tests the connection and "
             "switches it on."),
    ([SET_UP[0]], "This enters the credentials."),
    ([APPROVE], "This lets the source use its credentials."),
    ([TEST], "This tests the connection."),
    ([ENABLE], "This switches the source on."),
    ([SET_UP[0], APPROVE], "This enters the credentials and lets the source use them."),
    ([TEST, ENABLE], "This tests the connection and switches the source on."),
]  # fmt: skip


def test_the_card_says_what_the_click_does(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    for asked_for, words in SENTENCES:
        fake.begin(words)
        person.shows(ready(fake, steps=asked_for))
        assert lines(page) == [words, IN_YOUR_NAME]


@pytest.mark.parametrize("how", ["pointer", " ", "Enter"])
def test_holding(how: str, person: Decider, page: Page, fake: RequestConsole) -> None:
    person.shows(ready(fake, since={}))

    def down() -> None:
        if how == "pointer":
            x, y = page.point(HOLD)
            page.mouse("mouseMoved", x, y)
            page.mouse("mousePressed", x, y)
        else:
            page.focus(HOLD)
            page.key(how, up=False)

    def up() -> None:
        if how == "pointer":
            page.mouse("mouseReleased", *page.point(HOLD))
        else:
            page.key(how, down=False)

    down()
    person.pass_(1399)
    up()
    person.pass_(1400)
    page.quiet()
    assert person.sent() == []
    assert not page.exists("dialog")
    down()
    person.pass_(1400)
    up()
    person.says("Request 42 is confirmed.")
    assert person.verbs() == ["POST confirm"]
    assert not page.exists("dialog")


def test_a_hold_after_one_that_the_server_refused(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    person.shows(ready(fake, since={}))
    stub.once("POST", ".*", Answer(503, {}))
    person.hold()
    person.says("The service is not ready. Try again in a moment.")
    person.pass_()
    assert not page.exists(f"{HOLD}.is-done")
    person.hold()
    person.says("Request 42 is confirmed.")


@pytest.mark.parametrize("answer", ["Cancel", "Escape", "Confirm request 42"])
def test_the_dialog_for_a_click_without_a_hold(
    answer: str, person: Decider, page: Page, fake: RequestConsole
) -> None:
    fake.row("issue-tracker").unconfirmed = True
    person.shows(ready(fake, since={}))
    page.focus(HOLD)
    page.js(LIKE_A_READER, HOLD)
    page.wait("document.querySelector('dialog')?.open")
    said = lines(page)
    assert said[-1] == HOW
    assert page.texts("dialog h2") == ["Confirm request 42?"]
    assert page.texts("dialog p") == said[:-1]  # the words of the card
    assert ELSEWHERE in page.texts("dialog p")
    assert sorted(page.texts("dialog button")) == ["Cancel", "Confirm request 42"]
    assert "issue-tracker" not in page.text("dialog")
    page.quiet()
    assert person.sent() == []
    if answer == "Escape":
        page.key("Escape")
    else:
        page.click(answer, "dialog button")
    page.wait("!document.querySelector('dialog')")
    if answer == "Confirm request 42":
        person.says("Request 42 is confirmed.")
        return
    page.quiet()
    assert person.sent() == []
    assert page.js("document.activeElement === document.querySelector($0)", HOLD)
    assert person.offered()["confirm"] == "on"


def test_nothing_is_sent_that_nobody_clicked(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """Every state of the view, its readings and the time: no write."""
    asked = ready(fake)
    person.catch_timers()
    person.shows(asked)
    person.type("s3cret")
    for change in (lambda: None, lambda: setattr(asked, "asked_at", "2026-12-22T14:00:01Z"),
                   lambda: asked.moved("queued", "operator-two"),
                   lambda: asked.moved("running", "operator-two")):  # fmt: skip
        change()
        person.refresh()
        person.pass_(5000)
        person.five_seconds()
        page.quiet()
    assert person.sent() == []
    assert f"GET {ONE}" in stub.lines()
