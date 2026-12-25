"""The dialog before settings that nobody has confirmed are used, in the list and the detail view
(``docs/work/M13-31.md``, criterion 5 of ``docs/work/M13-28.md``)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.console.fake import FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_support import (
    ADDED,
    DIALOG,
    GO,
    HOLD,
    act,
    buttons,
    catch_holds,
    confirming,
    draft,
    end_hold,
    go_on,
    gone,
    opened,
    shows,
    used,
    user,
)
from tests.console.stub import Answer, Stub, refusal

ONE = "api/sources/{id}"
ENABLE, TEST, READ = f"POST {ONE}/enable", f"POST {ONE}/test", f"GET {ONE}"
VIEWS = pytest.mark.parametrize("view", ["list", "detail", "test"])
SENDS = {"list": ENABLE, "detail": ENABLE, "test": TEST}
WORDS = {
    "list": "Confirm and switch on",
    "detail": "Confirm and switch on",
    "test": "Confirm and test",
}
TOLD = "The settings were changed since they were read."


@pytest.fixture
def row(fake: FakeConsole) -> Row:
    return draft(fake)


def lines(operator: Operator, row: Row) -> list[str]:
    """Every request but the refresh of the list."""
    found = [line.replace(row.id, "{id}") for line in operator.stub.lines()]
    return [line for line in found if line != "GET api/sources"]


def done(page: Page, view: str) -> None:
    page.wait_text("Test passed" if view == "test" else "client-draft is on.")


def move(row: Row, host: str = "elsewhere.example.org") -> None:
    """The client writes another address."""
    row.settings = {**row.settings, "base_url": f"https://{host}"}
    row.approve()


def described(page: Page) -> str:
    """What a screen reader says of "Cancel" beside its name."""
    (found,) = (n for n in page.tree() if n["role"] == "button" and n["name"] == "Cancel")
    return str(found["description"])


def switch(page: Page, view: str) -> tuple[bool, str]:
    where = ".t-flip" if view == "list" else ".status-card"
    page.wait("document.querySelector($0).getAttribute('aria-busy') !== 'true'", f"{where} .switch")
    on = page.js("document.querySelector($0).checked", f"{where} .switch")
    return on, page.text(f"{where} .switch-state")


@VIEWS
def test_nothing_is_sent_before_the_person_goes_on(
    view: str, operator: Operator, page: Page, row: Row
) -> None:
    shows(operator, view, row)
    act(operator, view, row)
    text = opened(page)
    page.quiet()
    assert operator.writes() == []
    # The list asks for the settings on the click; the detail view shows what it has.
    assert lines(operator, row) == ([READ] if view == "list" else [])
    assert "This source was added over MCP. No person has confirmed its settings." in text
    for each in ("client-draft", "Confluence", "https://wiki.example.org:443", '"key": "ENG"'):
        assert each in text
    for each in ("0 * * * * every hour", "0 2 * * * daily at 02:00 UTC"):
        assert each in text
    assert buttons(page) == [WORDS[view], "Cancel"]
    digest = row.digest
    go_on(page)
    done(page, view)
    page.quiet()
    assert operator.write_lines() == [SENDS[view]]
    assert operator.writes()[0].json == confirming(digest)
    assert not row.unconfirmed
    # A confirmed test is followed by one reading, since its report does not say it.
    assert lines(operator, row)[1:] == {"list": [ENABLE], "detail": [], "test": [READ]}[view]
    page.wait("[...document.querySelectorAll('.unconfirmed')].every(e => !e.checkVisibility())")
    # Confirmed is confirmed: no other dialog.
    if view == "test":
        act(operator, view, row)
        operator.idle()
        assert operator.writes()[-1].json == confirming(digest, shown=False)


@VIEWS
@pytest.mark.parametrize("how", ["button", "escape"])
def test_cancel_sends_nothing_and_the_next_click_asks_again(
    view: str, how: str, operator: Operator, page: Page, row: Row
) -> None:
    shows(operator, view, row)
    where = ".t-flip .switch" if view == "list" else ".status-card .switch"
    for _ in range(2):
        act(operator, view, row)
        opened(page)
        if how == "button":
            page.click("Cancel", "button")
        else:
            page.key("Escape")
        gone(page)
        page.quiet()
        operator.idle()
        assert operator.writes() == []
        assert operator.toasts() == []
        assert row.unconfirmed
        if view == "test":
            assert page.text(".report") == ""
            assert page.js("document.activeElement.textContent") == "Test connection"
        else:
            assert switch(page, view) == (False, "Draft")
            assert page.js("document.activeElement === document.querySelector($0)", where)


def test_the_views_say_that_nobody_has_confirmed_them(
    operator: Operator, page: Page, row: Row
) -> None:
    operator.sources_again()
    assert page.texts(".unconfirmed") == [ADDED]
    assert page.js(
        "document.querySelector('.unconfirmed:not([hidden])').closest('.source-card')"
        ".querySelector('.source-name').textContent"
    ) == (row.name)
    operator.detail(row)
    assert page.texts(".unconfirmed") == [ADDED]
    operator.detail(operator.fake.row("team-share"))
    assert page.texts(".unconfirmed") == []


# --- which digest is sent -------------------------------------------------------------------------


@pytest.mark.parametrize("checks", [True, False], ids=["checking", "not-checking"])
def test_the_list_shows_and_sends_what_it_read_on_the_click(
    checks: bool, operator: Operator, page: Page, fake: FakeConsole, row: Row
) -> None:
    """The row of the list is older: its digest came without settings and is not sent."""
    fake.checks_digest = checks
    shows(operator, "list", row)
    old = row.digest
    move(row)
    act(operator, "list", row)
    text = opened(page)
    assert "elsewhere.example.org" in text
    assert "wiki.example.org" not in text
    go_on(page)
    done(page, "list")
    assert [each.json for each in operator.writes()] == [confirming(row.digest)]
    assert row.digest != old


@VIEWS
@pytest.mark.parametrize("checks", [True, False], ids=["checking", "not-checking"])
def test_a_refresh_changes_neither_the_dialog_nor_what_is_sent(
    view: str, checks: bool, operator: Operator, page: Page, stub: Stub, fake: FakeConsole, row: Row
) -> None:
    fake.checks_digest = checks
    shows(operator, view, row)
    path = "api/sources" if view == "list" else f"api/sources/{row.id}"
    gate = stub.hold("GET", path)  # a refresh that is under way when the dialog opens
    page.tick()
    gate.wait_arrived()
    act(operator, view, row)
    before = opened(page)
    digest = row.digest
    move(row)
    gate.release()
    page.quiet()
    page.tick()  # and none starts while it is open
    page.quiet()
    assert opened(page) == before
    go_on(page)
    page.wait_text(TOLD if checks else "Test passed" if view == "test" else "client-draft is on.")
    assert [each.json for each in operator.writes()] == [confirming(digest)]
    assert row.digest != digest


@VIEWS
def test_after_changed_only_the_source_is_read_and_the_next_click_asks_anew(
    view: str, operator: Operator, page: Page, row: Row
) -> None:
    shows(operator, view, row)
    act(operator, view, row)
    opened(page)
    move(row)
    row.schedule = "*/7 * * * *"
    row.approve()
    operator.stub.forget()
    go_on(page)
    page.wait_text(TOLD)
    page.wait_text("every 7 min")
    page.quiet()
    operator.idle()
    assert lines(operator, row) == [SENDS[view], READ]
    assert operator.toasts() == [TOLD]
    assert not page.exists("dialog")
    assert row.unconfirmed
    act(operator, view, row)
    assert "elsewhere.example.org" in opened(page)
    assert len(operator.writes()) == 1
    go_on(page)
    done(page, view)
    assert operator.writes()[-1].json == confirming(row.digest)


def test_one_that_somebody_confirmed_meanwhile_needs_no_dialog(
    operator: Operator, page: Page, row: Row
) -> None:
    shows(operator, "list", row)
    row.unconfirmed = False
    act(operator, "list", row)
    done(page, "list")
    assert not page.exists("dialog")
    assert [each.json for each in operator.writes()] == [confirming(row.digest, shown=False)]


def test_other_settings_that_somebody_confirmed_meanwhile_are_not_switched_on(
    operator: Operator, page: Page, row: Row
) -> None:
    """This person has seen neither them nor a dialog: the list sends the digest that it has."""
    shows(operator, "list", row)
    old = row.digest
    move(row)
    row.unconfirmed = False
    act(operator, "list", row)
    page.wait_text(TOLD)
    page.quiet()
    operator.idle()
    assert not page.exists("dialog")
    assert [each.json for each in operator.writes()] == [confirming(old, shown=False)]
    assert (row.state, switch(page, "list")) == ("draft", (False, "Draft"))


def test_a_dialog_that_could_not_open_confirms_nothing(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole, row: Row
) -> None:
    """The answer for one source comes while the dialog of another one is open."""
    other = draft(fake)
    other.name = "other-draft"
    shows(operator, "list", row)
    gate = stub.hold("GET", f"api/sources/{row.id}")
    operator.flip(row.name)
    gate.wait_arrived()
    operator.flip(other.name)
    text = opened(page)
    gate.release()
    page.quiet()
    assert opened(page) == text
    assert "other-draft" in text
    assert operator.writes() == []
    go_on(page)
    page.wait_text("other-draft is on.")
    page.quiet()
    operator.idle()
    assert [each.path for each in operator.writes()] == [f"api/sources/{other.id}/enable"]
    assert row.unconfirmed
    assert operator.card(row.name)["on"] is False


def test_switching_off_needs_no_dialog(operator: Operator, page: Page, row: Row) -> None:
    row.state = "on"
    shows(operator, "list", row)
    act(operator, "list", row)
    page.wait_text("client-draft is off.")
    assert [each.json for each in operator.writes()] == [{}]
    assert row.unconfirmed


# --- leaving, and the end of the session ----------------------------------------------------------


def test_an_answer_for_a_list_that_was_left_opens_nothing(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole, row: Row
) -> None:
    shows(operator, "list", row)
    gate = stub.hold("GET", f"api/sources/{row.id}")
    act(operator, "list", row)
    gate.wait_arrived()
    operator.detail(fake.row("team-share"))
    gate.release()
    page.quiet()
    assert not page.exists("dialog")
    assert operator.writes() == []


@VIEWS
def test_leaving_the_view_ends_the_dialog(
    view: str, operator: Operator, page: Page, row: Row
) -> None:
    shows(operator, view, row)
    act(operator, view, row)
    opened(page)
    operator.go("#/add")
    page.quiet()
    assert not page.exists("dialog")
    assert operator.writes() == []


@VIEWS
def test_the_end_of_the_session_ends_the_dialog(
    view: str, operator: Operator, page: Page, stub: Stub, row: Row
) -> None:
    shows(operator, view, row)
    path = "api/sources" if view == "list" else f"api/sources/{row.id}"
    gate = stub.hold("GET", path, Answer(401, {}))
    page.tick()
    gate.wait_arrived()
    act(operator, view, row)
    opened(page)
    gate.release()
    page.wait("document.querySelector('.sign-in-dialog')?.open")
    page.quiet()
    assert not page.exists(DIALOG)
    assert operator.writes() == []


@pytest.mark.parametrize("answer", [Answer(503, {}), refusal(404, "not_found", "No such source.")])
def test_settings_that_cannot_be_read_are_not_used(
    answer: Answer, operator: Operator, page: Page, stub: Stub, row: Row
) -> None:
    shows(operator, "list", row)
    stub.once("GET", f"api/sources/{row.id}", answer)
    act(operator, "list", row)
    page.wait("document.querySelector('.toast.is-failure')")
    page.quiet()
    assert switch(page, "list") == (False, "Draft")
    assert not page.exists("dialog")
    assert operator.writes() == []


# --- the button -----------------------------------------------------------------------------------


def test_the_second_click_of_a_double_click_does_not_confirm(
    operator: Operator, page: Page, row: Row
) -> None:
    shows(operator, "test", row)
    act(operator, "test", row)
    opened(page)
    x, y = page.point(GO)
    for kind in ("mousePressed", "mouseReleased"):
        params = {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 2}
        page.call("Input.dispatchMouseEvent", params)
    page.quiet()
    assert page.exists(DIALOG)
    assert operator.writes() == []
    go_on(page)
    done(page, "test")


@VIEWS
@pytest.mark.parametrize("use", ["new", "changed"])
def test_a_credential_for_another_address_needs_a_hold(
    view: str, use: str, operator: Operator, page: Page, row: Row
) -> None:
    used(row, use, user())
    shows(operator, view, row)
    catch_holds(page)
    act(operator, view, row)
    text = opened(page)
    assert buttons(page) == [WORDS[view].replace("Confirm", "Hold to confirm"), "Cancel"]
    assert "Hold the button to go on." in text
    assert "team-wiki" in text
    assert "https://known.example.org:443" in text
    page.click(None, HOLD)
    page.quiet()
    assert end_hold(page) == 0  # let go before the time was over
    assert opened(page) == text
    assert operator.writes() == []
    page.mouse("mousePressed", *page.point(HOLD))
    page.wait("window.holds.size === 1")
    assert operator.writes() == []
    assert end_hold(page) == 1
    gone(page)
    done(page, view)
    assert [each.json for each in operator.writes()] == [confirming(row.digest)]


def test_a_dialog_that_ends_during_a_hold_sends_nothing(
    operator: Operator, page: Page, row: Row
) -> None:
    used(row, "new", user())
    shows(operator, "detail", row)
    catch_holds(page)
    act(operator, "detail", row)
    opened(page)
    page.mouse("mousePressed", *page.point(HOLD))
    page.wait("window.holds.size === 1")
    page.key("Escape")
    gone(page)
    assert end_hold(page) == 0
    page.quiet()
    assert operator.writes() == []


@VIEWS
@pytest.mark.parametrize("use", ["new", "changed"])
def test_a_click_that_no_hold_can_precede_asks_once_more(
    view: str, use: str, operator: Operator, page: Page, row: Row
) -> None:
    used(row, use, user())
    shows(operator, view, row)
    for answer in ("Cancel", "Escape", "Go on"):
        act(operator, view, row)
        opened(page)
        page.js("document.querySelector($0).click()", HOLD)
        page.quiet()
        assert operator.writes() == []
        assert buttons(page) == ["Cancel", "Go on"]
        assert "Do you want to go on?" in page.text(f"{DIALOG} .review-actions")
        assert page.js("document.activeElement.textContent") == "Cancel"
        assert described(page).endswith("Do you want to go on?")
        if answer == "Escape":
            page.key("Escape")
        else:
            page.js(
                "[...document.querySelectorAll('dialog button')]"
                ".find(e => e.textContent === $0).click()",
                answer,
            )
        gone(page)
        page.quiet()
        if answer != "Go on":
            operator.idle()
            assert operator.writes() == []
    done(page, view)
    assert [each.json for each in operator.writes()] == [confirming(row.digest)]


@pytest.mark.parametrize("use", ["own", "approved", "known", "first"])
def test_every_other_use_needs_a_click_alone(
    use: str, operator: Operator, page: Page, row: Row
) -> None:
    users: tuple[dict[str, Any], ...] = (user(),) if use == "known" else ()
    used(row, use, *users, valid=use != "own")  # only a `console:` name is a source's own
    shows(operator, "test", row)
    act(operator, "test", row)
    opened(page)
    assert buttons(page) == ["Confirm and test", "Cancel"]


# --- the keyboard and a screen reader -------------------------------------------------------------


@VIEWS
@pytest.mark.parametrize("held", [False, True], ids=["click", "hold"])
def test_the_focus_starts_at_cancel_stays_inside_and_goes_back(
    view: str, held: bool, operator: Operator, page: Page, row: Row
) -> None:
    if held:
        used(row, "new", user())
    shows(operator, view, row)
    if view == "list":
        page.js(
            "[...document.querySelectorAll('.source-card')].find(e =>"
            " e.querySelector('.source-name').textContent === $0).classList.add('t-flip')",
            row.name,
        )
    where = {"list": ".t-flip .switch", "detail": ".status-card .switch"}.get(view)
    if where is None:
        page.focus("button", "Test connection")
        page.key("Enter")
    else:
        page.focus(where)
        page.key(" ")
    opened(page)
    assert page.js("document.activeElement.textContent") == "Cancel"
    assert page.js("document.querySelector('.review-body').scrollTop") == 0
    dialogs = [node for node in page.tree() if node["role"] == "dialog"]
    assert [node["name"] for node in dialogs] == ["Settings that nobody has confirmed"]
    assert dialogs[0]["description"].startswith("This source was added over MCP.")
    seen = set()
    for _ in range(8):
        page.key("Tab")
        # `body` is the browser's own controls, where the focus passes the end.
        assert page.js("document.activeElement.closest('dialog, body') !== null")
        inside = page.js(
            "(e => e === document.body ? '' : e.closest('dialog') ? e.textContent.slice(0, 20)"
            " : 'outside')(document.activeElement)"
        )
        assert inside != "outside"
        seen.add(inside)
    assert "Cancel" in seen
    assert any(each.startswith(("Confirm", "Hold")) for each in seen)
    assert any(each.startswith("{") for each in seen)  # the settings can be scrolled
    page.key("Escape")
    gone(page)
    if where is None:
        assert page.js("document.activeElement.textContent") == "Test connection"
    else:
        assert page.js("document.activeElement === document.querySelector($0)", where)


@pytest.mark.parametrize("held", [False, True], ids=["click", "hold"])
def test_the_keyboard_can_confirm(held: bool, operator: Operator, page: Page, row: Row) -> None:
    if held:
        used(row, "new", user())
    shows(operator, "detail", row)
    catch_holds(page)
    act(operator, "detail", row)
    opened(page)
    page.focus(HOLD if held else GO)
    page.key("Enter", up=not held)
    if held:
        page.wait("window.holds.size === 1")
        assert end_hold(page) == 1
        page.key("Enter", down=False)
    done(page, "detail")
    assert [each.json for each in operator.writes()] == [confirming(row.digest)]


def test_settings_of_64_kib_can_be_read_to_their_end(
    operator: Operator, page: Page, row: Row
) -> None:
    row.settings = {**row.settings, "spaces": [0] * 20_000}
    row.approve()
    shows(operator, "test", row)
    act(operator, "test", row)
    text = opened(page)
    whole = page.text(".settings-text")
    assert (json.loads(whole), len(whole) > 65_536) == (row.settings, True)
    assert f"As JSON, {len(whole.splitlines())} lines." in text
    # The box scrolls by itself; the buttons are in their place.
    assert page.js(
        "(e => { e.scrollTop = e.scrollHeight; return e.scrollTop > 0 && e.clientHeight < 500; })"
        "(document.querySelector('.settings-text'))"
    )
    assert page.js(
        "(r => r.top >= 0 && r.bottom <= innerHeight)"
        "(document.querySelector($0).getBoundingClientRect())",
        GO,
    )
