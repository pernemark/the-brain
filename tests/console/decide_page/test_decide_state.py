"""The state of the source on the page of a request (``docs/work/M13-40.md`` decision 5 and
criterion 7), against the stub. With the process: ``tests/worker/test_console_confirm.py``."""

from __future__ import annotations

from typing import Any

import pytest

from tests.console.decide_page.decider import (
    CHANGED,
    CLEARED,
    HOLD,
    MISSING,
    Decider,
    steps,
    two,
)
from tests.console.decide_page.test_screen import ONE
from tests.console.fake import Row
from tests.console.fake_requests import RequestConsole
from tests.console.page import Page
from tests.console.request_page.test_shown_again import HIDDEN, SHOWN
from tests.console.stub import Answer, Request, Stub

UNKNOWN = "it is not known for which address it was entered"


def show_now(person: Decider) -> None:
    person.page.click("Show it as it is now", "button")
    person.page.quiet()
    person.pass_()


def test_another_state_with_the_same_digest_is_a_change(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    asked, row = fake.ask(), fake.row("issue-tracker")
    person.shows(asked)
    person.type("s3cret")
    page.js("(() => { window.kept = document.querySelector('.secret'); })()")
    digest = row.digest
    row.away_and_back()
    assert row.digest == digest
    person.refresh()
    person.pass_()
    assert person.offered() == {"reject": "on", "confirm": None, "fields": None, "why": CHANGED}
    assert page.js("window.kept.value") == ""
    assert page.text(".request-fields") == CLEARED
    assert person.sent() == []


def test_a_value_that_this_view_stored_is_its_own_only_in_the_same_state(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    asked, row = fake.ask(), fake.row("issue-tracker")
    person.shows(asked)
    state = row.source_state
    person.type("s3cret")
    person.store()
    person.says("The credential is stored.")
    assert person.sent()[0][1]["shown_state"] == state != row.source_state
    assert UNKNOWN not in page.text(".request-fields")
    row.away_and_back()
    person.refresh()
    show_now(person)
    assert person.sent()[1:] == []
    assert UNKNOWN in page.text(".request-fields")
    # The control: a value stored now counts again, and the confirmation has the state that the
    # answer to it gave.
    now = row.source_state
    person.type("again")
    person.store()
    person.says("The credential is stored.")
    assert UNKNOWN not in page.text(".request-fields")
    person.pass_()
    person.confirm()
    person.says("Request 42 is confirmed.")
    assert [body["shown_state"] for _, body in person.sent()] == [
        state,
        now,
        row.source_state,
    ]


STORED_NOW = "Stored just now, for these settings."


def both_stored(person: Decider, page: Page, fake: RequestConsole) -> Row:
    """Two credentials that this view has stored, one after the other."""
    row = fake.row("issue-tracker")
    row.settings = two()
    person.shows(fake.ask(steps=steps("key", "token")))
    states = [row.source_state]
    person.type("one", 1, 2)
    person.type("two", 2, 2)
    person.store()
    person.says("Credentials 1 and 2 of 2 are stored.")
    states += [body["shown_state"] for _, body in person.sent()]
    assert states[0] == states[1] != states[2] != row.source_state
    person.pass_()
    assert page.texts(".request-fields .hint").count(STORED_NOW) == 2
    assert UNKNOWN not in page.visible_text()
    assert not page.exists(HOLD)
    return row


def test_two_own_values_until_somebody_else_stores_one(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    """``docs/work/M13-41.md`` criterion 8. The time of the other credential is as it was: nobody
    knows for which address both are, so neither counts as this view's own."""
    row = both_stored(person, page, fake)
    person.type("s3cret", 1, 2)
    row.store("console:key")
    person.refresh()
    show_now(person)
    assert person.typed() == ["", ""]
    assert STORED_NOW not in page.visible_text()
    assert page.text(".request-fields").count(UNKNOWN) == 2
    assert page.exists(HOLD)
    assert len(person.sent()) == 2


def test_an_own_value_has_the_time_of_its_answer(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """The state alone does not do either."""
    both_stored(person, page, fake)

    def other(request: Request) -> Answer:
        answer = fake(request)
        for each in answer.body["request"]["credentials"]:
            if each["name"] == "console:key":
                each["stored_at"] = "2026-12-22T14:38:59.000001Z"
        return answer

    for _ in range(2):  # at the refresh, and at "Show it as it is now"
        stub.once("GET", ONE, other)
    person.refresh()
    if person.offered()["why"] == CHANGED:
        show_now(person)
    assert page.texts(".request-fields .hint").count(STORED_NOW) == 1
    assert page.text(".request-fields").count(UNKNOWN) == 1


def test_a_state_that_the_next_reading_does_not_have_counts_as_changed(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    asked = fake.ask()

    def other(request: Request) -> Answer:
        answer = fake(request)
        answer.body["source"]["source_state"] = "2" * 64
        return answer

    person.shows(asked)
    stub.once("PUT", ".*", other)
    person.type("s3cret")
    person.store()
    person.says("The credential is stored.")
    assert person.notice() != ""  # somebody else has changed the source since
    show_now(person)
    assert "Stored just now" not in page.visible_text()
    assert UNKNOWN in page.text(".request-fields")
    assert person.verbs() == ["PUT credentials/token"]


@pytest.mark.parametrize("state", [None, 7, ""])
def test_without_the_state_of_its_source_a_request_is_not_confirmed(
    state: Any, person: Decider, page: Page, fake: RequestConsole
) -> None:
    fake.outside = True
    row = fake.row("issue-tracker")
    row.stored.add("console:token")
    asked = fake.ask()
    detail = {**asked.detail()["source_detail"], "source_state": state}
    asked.shown = {"source_state": state, "source_detail": detail}
    person.go(f"#/requests/{asked.number}")
    page.quiet()
    person.pass_()
    assert person.offered()["confirm"] != "on"
    assert person.sent() == []


def test_the_states_of_the_request_and_of_its_settings_are_one(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    fake.outside = True
    asked = fake.ask()
    asked.shown = {"source_state": "3" * 64}
    person.go(f"#/requests/{asked.number}")
    page.wait_text("could not be read")
    assert not page.exists(".decide")


def test_a_hidden_tab_keeps_what_is_typed(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """The page of a request is read while a value is typed, as every 30 seconds: only a change
    clears it."""
    asked = fake.ask()
    person.shows(asked)
    assert person.offered()["why"] == MISSING
    person.type("s3cret")
    page.js(HIDDEN)
    page.js(SHOWN)
    page.quiet()
    assert stub.lines() == []
    page.js("delete document.hidden")
    page.js(SHOWN)
    page.quiet()
    assert stub.lines().count(f"GET api/requests/{asked.number}") == 1
    assert person.typed() == ["s3cret"]
