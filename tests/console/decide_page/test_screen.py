"""What is sent belongs to what is on the screen (criterion 3), what a reading does while somebody
types, holds or is asked (criteria 7 and 8), and which reading counts after an act (amendment 5)."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable

import pytest

from tests.console.decide_page.decider import (
    CARD,
    CHANGED,
    CLEARED,
    CONFIRM,
    ERROR_WAITS,
    HOLD,
    REJECT,
    WHY,
    Decider,
)
from tests.console.decide_page.test_offer import ready
from tests.console.fake_requests import Asked, RequestConsole
from tests.console.page import Page
from tests.console.request_page.reader import CHANGED as ABOVE
from tests.console.request_page.reader import NOTICE, SHOW_NOW
from tests.console.stub import Answer, Request, Stub, refusal

ONE = "api/requests/42"
CHANGED_CONFIRM = "This request or its source has changed. Nothing was confirmed."
OTHER = "The state of this request has changed."
ALL = {"reject": "on", "confirm": "on", "fields": "on", "why": None}
OFF = {"reject": "off", "confirm": "off", "fields": "off", "why": None}
GONE = {"reject": None, "confirm": None, "fields": None, "why": None}
PLACE = "document.querySelector($0).getBoundingClientRect().y + scrollY"


def show_now(person: Decider) -> None:
    person.page.click(SHOW_NOW, "button")
    person.page.wait("document.querySelector($0).textContent !== $1", NOTICE, ABOVE)
    person.page.quiet()


def snapshot(asked: Asked, fake: RequestConsole) -> Answer:
    """The answer to a reading of this moment."""
    return Answer(200, copy.deepcopy({"now": fake.now, "request": asked.detail()}))


def test_settings_that_change_and_change_back(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    """The A, B, A of ``docs/work/M13-18.md`` criterion 3."""
    asked, row = ready(fake), fake.row("issue-tracker")
    first = row.schedule
    person.shows(asked)
    person.type("s3cret")
    page.js("(() => { window.kept = document.querySelector('.secret'); })()")
    for schedule in ("9 * * * *", first, "8 * * * *", first):
        row.schedule = schedule
        person.refresh()
        person.pass_()
        assert person.offered() == {"reject": "on", "confirm": None, "fields": None, "why": CHANGED}
        assert page.js("window.kept.value") == ""
        assert page.text(".request-fields") == CLEARED
        assert person.notice() == ABOVE
    show_now(person)
    assert person.offered() == {**OFF, "fields": "on"}  # the second is for the buttons
    person.pass_()
    assert person.offered() == ALL
    assert person.typed() == [""]
    person.type("again")
    before = row.source_state
    person.store()
    person.says("The credential is stored.")
    person.pass_()
    state = row.source_state
    person.confirm()
    person.says("Request 42 is confirmed.")
    assert [body for _, body in person.sent()] == [
        {
            "expected_digest": row.digest,
            "shown_state": before,
            "unconfirmed_shown": True,
            "value": "again",
        },
        {"shown_digest": row.digest, "shown_state": state, "asked_at": asked.asked_at},
    ]


@pytest.mark.parametrize("key", ["settings_digest", "id"])
def test_a_value_that_was_stored_for_something_else(
    key: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """The answer of the ``PUT`` is about other settings or another source: ``changed``."""
    asked = fake.ask()

    def other(request: Request) -> Answer:
        answer = fake(request)
        answer.body["source"][key] = (
            "2" * 64 if key == "settings_digest" else fake.row("eng-wiki").id
        )
        return answer

    person.shows(asked)
    stub.once("PUT", ".*", other)
    person.type("s3cret")
    person.store()
    person.says("This request or its source has changed. The value may have been stored.")
    assert "Stored just now" not in page.visible_text()
    assert "it is not known for which address it was entered" in page.text(".request-fields")
    assert person.verbs() == ["PUT credentials/token"]


def test_a_request_about_two_sources_is_not_shown(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """No value can go to another source than the one on the screen."""
    asked, row = ready(fake), fake.row("issue-tracker")
    fake.outside = True
    other = {**asked.line()["source"], "id": fake.row("eng-wiki").id}
    for changes in ({"source": other}, {"source_detail": {**row.detail(), "id": other["id"]}}):
        asked.shown = changes
        person.go("#/requests")
        person.go("#/requests/42")
        page.wait_text("could not be read")
        assert not page.exists(".decide")
        assert not page.exists("textarea")
    # While it is open: nothing of that answer is used.
    asked.shown = {}
    person.shows(asked)
    asked.shown = changes
    person.refresh()
    assert person.offered() == ALL
    person.reject()
    person.says("Request 42 is rejected. The request could not be read again.")
    assert person.offered() == OFF
    assert stub.writes()[0].path == f"{ONE}/reject"


def test_which_request_was_on_the_screen(person: Decider, page: Page, fake: RequestConsole) -> None:
    """After a restore of the database another request can have the number."""
    asked = ready(fake)
    person.shows(asked)
    first, asked.asked_at = asked.asked_at, "2026-12-22T14:00:01Z"
    person.confirm()  # nothing was read since
    person.says(CHANGED_CONFIRM)
    assert person.sent()[-1][1]["asked_at"] == first
    assert person.offered() == {**OFF, "fields": "on"}
    asked.asked_at = "2026-12-22T14:00:02Z"
    person.refresh()  # another one, seen by a reading
    person.pass_()
    assert person.offered()["why"] == CHANGED
    assert len(person.sent()) == 1
    show_now(person)
    person.pass_()
    person.confirm()
    person.says("Request 42 is confirmed.")
    assert person.sent()[-1][1]["asked_at"] == asked.asked_at


@pytest.mark.parametrize("state", ["queued", "rejected", "withdrawn", "expired"])
def test_decided_elsewhere(state: str, person: Decider, page: Page, fake: RequestConsole) -> None:
    asked = ready(fake)
    person.shows(asked)
    person.type("s3cret")
    page.js("(() => { window.kept = document.querySelector('.secret'); })()")
    asked.moved(state, None if state in ("withdrawn", "expired") else "operator-two")
    person.refresh()
    assert page.js("window.kept.value") == ""
    assert person.offered() == GONE
    assert not page.exists(CARD)
    assert person.line() == CLEARED
    assert person.notice() == OTHER
    assert page.js("document.activeElement.textContent") == OTHER
    assert person.sent() == []


# --- a hold and a dialog, and a reading that comes ------------------------------------------------


def _nothing(asked: Asked, fake: RequestConsole) -> None:
    fake.now = "2026-12-22T14:41:00Z"


def _digest(asked: Asked, fake: RequestConsole) -> None:
    fake.row("issue-tracker").schedule = "9 * * * *"


def _state(asked: Asked, fake: RequestConsole) -> None:
    asked.moved("withdrawn", None)


READINGS: dict[str, Callable[[Asked, RequestConsole], None]] = {
    "nothing new": _nothing,
    "another digest": _digest,
    "another state": _state,
}


@pytest.mark.parametrize("reading", READINGS)
def test_a_hold_ends_when_the_request_is_read(
    reading: str, person: Decider, page: Page, fake: RequestConsole
) -> None:
    asked = ready(fake, since={})  # stored, nobody knows for what: it has to be held
    person.shows(asked)
    x, y = page.point(HOLD)
    page.mouse("mouseMoved", x, y)
    page.mouse("mousePressed", x, y)
    person.pass_(1399)
    assert page.exists(f"{HOLD}.is-holding")
    READINGS[reading](asked, fake)
    person.refresh()
    assert not page.exists(f"{HOLD}.is-holding")
    person.pass_(5000)
    page.mouse("mouseReleased", x, y)
    page.quiet()
    assert person.sent() == []
    if reading == "nothing new":
        assert person.offered()["confirm"] == "on"  # and no second begins
        person.hold()
        person.says("Request 42 is confirmed.")


@pytest.mark.parametrize("reading", [*READINGS, "the end of the session"])
def test_a_reading_under_an_open_dialog(
    reading: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """One that was under way when it opened."""
    asked = ready(fake, since={})
    person.shows(asked)
    ends = reading == "the end of the session"
    if not ends:
        READINGS[reading](asked, fake)
    gate = stub.hold("GET", ONE, Answer(401, {}) if ends else None)
    page.tick()
    gate.wait_arrived()
    page.js("document.querySelector($0).click()", HOLD)  # as a screen reader does
    page.wait("document.querySelector('dialog')?.open")
    gate.release()
    if reading == "nothing new":
        page.quiet()
        page.click("Confirm request 42", "dialog button")
        person.says("Request 42 is confirmed.")
        assert person.verbs() == ["POST confirm"]
        return
    if ends:
        page.wait("document.querySelector('dialog .sign-in')")
        assert len(page.texts("dialog")) == 1
        assert "Confirm" not in page.text("dialog")
    else:
        page.wait("!document.querySelector('dialog')")
    page.quiet()
    assert person.sent() == []


# --- which reading counts after an act ------------------------------------------------------------


@pytest.mark.parametrize("act", ["store", "confirm", "reject"])
@pytest.mark.parametrize("comes", ["during", "after"])
def test_a_reading_from_before_the_act_is_not_used(
    comes: str, act: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """It says ``waiting`` for a request that is confirmed already."""
    asked = ready(fake)
    person.shows(asked)
    if act == "store":
        person.type("s3cret")
        person.pass_()
    early = stub.hold("GET", ONE, snapshot(asked, fake))
    page.tick()
    early.wait_arrived()
    method = "PUT" if act == "store" else "POST"
    write = stub.hold(method, ".*")
    after = stub.hold("GET", ONE)
    {"store": person.store, "confirm": person.confirm, "reject": person.reject}[act]()
    write.wait_arrived()
    stub.forget()
    page.tick()  # and no other one begins while it is sent
    page.quiet()
    assert stub.lines() == []

    def nothing_can_be_used() -> None:
        page.quiet()
        person.pass_()
        found = person.offered()
        assert (found["reject"], found["fields"]) == ("off", "off")
        assert found["confirm"] in ("off", None)
        assert "Waits for a person" in person.section("State")

    if comes == "during":
        early.release()
    nothing_can_be_used()
    write.release()
    after.wait_arrived()
    if comes == "after":
        early.release()
    nothing_can_be_used()
    after.release()
    person.says({"store": "The credential is stored.", "confirm": "Request 42 is confirmed.",
                 "reject": "Request 42 is rejected."}[act])  # fmt: skip
    person.pass_()
    assert person.offered() == (ALL if act == "store" else GONE)
    assert person.sent() == []  # it was sent once, before


def test_nothing_can_be_done_while_the_view_is_shown_as_it_is_now(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    asked = ready(fake)
    person.shows(asked)
    fake.row("issue-tracker").schedule = "9 * * * *"
    person.refresh()
    person.pass_()
    gate = stub.hold("GET", ONE)
    page.click(SHOW_NOW, "button")
    gate.wait_arrived()
    person.pass_()
    assert person.offered()["reject"] == "off"
    page.js("document.querySelector($0).click()", REJECT)
    gate.release()
    page.wait("document.querySelector($0).textContent === ''", NOTICE)
    page.quiet()
    assert person.sent() == []
    # And the other way round.
    fake.row("issue-tracker").schedule = "8 * * * *"
    person.refresh()
    person.pass_()
    write = stub.hold("POST", ".*")
    person.reject()
    write.wait_arrived()
    stub.forget()
    page.click(SHOW_NOW, "button")
    page.quiet()
    assert stub.lines() == []
    write.release()
    person.says("Request 42 is rejected.")


# --- the place of the buttons ---------------------------------------------------------------------


@pytest.mark.parametrize("typed", [True, False])
@pytest.mark.parametrize("width", [1280, 360])
def test_reject_stays_in_its_place(
    typed: bool, width: int, person: Decider, page: Page, fake: RequestConsole
) -> None:
    """When the view becomes outdated, and when "Confirm" comes and goes."""
    asked = fake.ask()
    page.size(width, 900)
    person.shows(asked)
    at = page.js(PLACE, REJECT)
    if typed:
        person.type("x")
    fake.row("issue-tracker").schedule = "9 * * * *"
    person.refresh()
    assert page.text(".request-fields") == (CLEARED if typed else "")
    assert page.js(PLACE, REJECT) == at
    assert page.texts(WHY) == [CHANGED]


@pytest.mark.parametrize("width", [1280, 360])
def test_the_two_buttons_keep_their_places(
    width: int, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    asked = ready(fake)
    page.size(width, 900)
    person.request(asked)
    places = [page.js(PLACE, each) for each in (REJECT, CONFIRM)]

    def same() -> bool:
        return [page.js(PLACE, each) for each in (REJECT, CONFIRM)] == places

    person.pass_()
    assert same()
    gate = stub.hold("POST", ".*", Answer(503, {}))
    person.confirm()
    gate.wait_arrived()
    assert same()
    gate.release()
    person.says(ERROR_WAITS)
    assert same()
    person.type("x")
    assert page.js(PLACE, REJECT) == places[0]
    person.type("")
    assert same()


# --- an answer that cannot be drawn ---------------------------------------------------------------


def undrawable(what: str, asked: Asked, fake: RequestConsole) -> Answer:
    """No server of today gives it: one part cannot be drawn, while everything that the decision
    hangs on is as it should be."""
    whole = snapshot(asked, fake)
    detail = whole.body["request"]["source_detail"]
    if what == "a host that is no text":
        detail["review"]["addresses"][0]["host"] = {"toString": 1, "valueOf": 1}
        return whole
    detail["settings"]["deep"] = "@"  # so deep that it cannot be written out again
    depth = 20_000
    return Answer(200, json.dumps(whole.body).replace('"@"', "[" * depth + "]" * depth).encode())


@pytest.mark.parametrize("what", ["too deep", "a host that is no text"])
@pytest.mark.parametrize("way", ["first", "show now", "after an act"])
def test_what_cannot_be_drawn_cannot_be_decided(
    way: str, what: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    page.expect_errors = True
    asked = ready(fake)
    if way == "first":
        stub.once("GET", ONE, undrawable(what, asked, fake))
        person.go(f"#/requests/{asked.number}")
        page.wait("document.querySelector('.load-failure')")
    else:
        person.shows(asked)
        asked.asked_at = "2026-12-22T14:00:01Z"
        if way == "show now":
            person.refresh()
        stub.once("GET", ONE, undrawable(what, asked, fake))
        if way == "show now":
            page.click(SHOW_NOW, "button")
            page.wait("!document.querySelector('.notice [aria-busy=true]')")
        else:
            stub.once("POST", ".*", refusal(409, "changed", "x"))
            person.confirm()
            person.says(CHANGED_CONFIRM)
    page.quiet()
    person.pass_()
    stub.forget()
    assert "on" not in person.offered().values()
    page.js("(() => { for (const each of document.querySelectorAll('.decide button')) each.click();"
            "})()")  # fmt: skip
    person.pass_(1400)
    page.quiet()
    assert stub.lines() == []
    # With an answer that it can draw everything is there again.
    if way == "first":
        page.click("Try again", "button")
    elif way == "show now":
        page.click(SHOW_NOW, "button")
    else:
        person.refresh()
    page.wait(
        "document.querySelector($0).textContent === ''"
        " && document.querySelector('.request-fields')?.checkVisibility()",
        NOTICE,
    )
    person.pass_()
    assert person.offered() == ALL
    person.confirm()
    page.quiet()
    assert person.sent()[-1][1]["asked_at"] == asked.asked_at
