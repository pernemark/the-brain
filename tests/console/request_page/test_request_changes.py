"""A request that changes while somebody reads it (criterion 7)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from tests.console.fake_requests import APPROVE, ENABLE, TEST, Asked, RequestConsole, result
from tests.console.page import Page
from tests.console.request_page.reader import CHANGED, COUNTED_FETCHES, NOTICE, SHOW_NOW, Reader
from tests.console.stub import Answer, Stub

ONE = "GET api/requests/42"
OTHER = "The state of this request has changed."
WAITS = "Waits for a person until 2026-12-23 14:00 UTC."


def detail(**changes: Any) -> Callable[[dict[str, Any]], None]:
    """Change keys of ``source_detail``; those of the line's source go with them."""

    def change(request: dict[str, Any]) -> None:
        request["source_detail"].update(changes)
        for key in request["source"]:
            request["source"][key] = request["source_detail"][key]

    return change


def whole(**changes: Any) -> Callable[[dict[str, Any]], None]:
    return lambda request: request.update(changes)


def credential(**changes: Any) -> Callable[[dict[str, Any]], None]:
    return lambda request: request["credentials"][0].update(changes)


def review(request: dict[str, Any]) -> None:
    request["source_detail"]["review"]["addresses"][0]["count"] = 2


# Every part that decision 4 compares, one at a time.
PARTS: dict[str, Callable[[dict[str, Any]], None]] = {
    "asked_at": whole(asked_at="2026-12-22T14:00:01Z"),
    "asked_by": whole(asked_by="operator-two"),
    "channel": whole(channel="console"),
    "needs_person": whole(needs_person=False),
    "expires_at": whole(expires_at="2026-12-23T14:00:01Z"),
    "steps": whole(steps=[APPROVE, ENABLE]),
    "a value of a step": whole(steps=[{**TEST, "sample": 6}]),
    "settings_digest": whole(settings_digest="1" * 64),
    "confirmable": whole(confirmable=False),
    "why_not": whole(why_not="invalid"),
    "asker_off": whole(asker_off=True),
    "credentials": credential(settings_since="same"),
    "a credential that was stored": credential(stored=True, stored_at="2026-12-22T14:38:00Z"),
    "proposed": whole(proposed={"changes_more": 0}),
    "result": whole(result=result(("test", "done", None))),
    "decided_by": whole(decided_by="operator"),
    "started_at": whole(started_at="2026-12-22T14:36:00Z"),
    "failed_code": whole(failed_code="busy"),
    "the source": lambda request: detail(id="0b8f7c52-2f8e-4b0e-9a3d-5f1f7f0a1c42")(request),
    "its name": detail(name="issue-tracker "),
    "its type": detail(connector_type="confluence"),
    "its state": detail(state="off"),
    "unconfirmed": detail(unconfirmed=True),
    "schedule": detail(schedule="1 * * * *"),
    "reconcile_schedule": detail(reconcile_schedule="0 3 * * *"),
    "settings": lambda request: request["source_detail"]["settings"].update(note=1),
    "review": review,
    "the digest of the source": detail(settings_digest="2" * 64),
}


WIDTHS = (320, 360, 412, 480, 599, 601, 1280)


def place(page: Page, width: int) -> float:
    """Where the view begins, below the line that says what has changed."""
    page.size(width, 900)
    return float(page.js("document.querySelector('.content').getBoundingClientRect().y"))


def check_part(part: str, reader: Reader, page: Page, stub: Stub, fake: RequestConsole) -> None:
    """The view stays, says it, and shows the new one only after the click."""
    asked = fake.ask(steps=[TEST])
    fake.outside = True  # one key alone
    text = reader.request(asked)
    assert reader.notice() == ""
    places = [place(page, width) for width in WIDTHS]
    changed = copy.deepcopy(asked.detail())
    PARTS[part](changed)
    assert changed != asked.detail()
    answer = {"now": "2026-12-22T19:00:00Z", "request": changed}
    stub.once("GET", "api/requests/42", Answer(200, answer))
    reader.refresh()
    assert reader.notice() == CHANGED
    assert page.text(".content") == text  # nothing of the later answer, its time neither
    assert [place(page, width) for width in WIDTHS] == places
    # It stays outdated when the next answer is again what is shown.
    reader.refresh()
    assert reader.notice() == CHANGED
    stub.once("GET", "api/requests/42", Answer(200, answer))
    page.click(SHOW_NOW)
    page.wait("document.querySelector($0).textContent === ''", NOTICE)
    assert page.js("document.activeElement.tagName") == "H1"
    assert not page.exists("button", SHOW_NOW)
    if part not in ("confirmable", "why_not", "channel", "needs_person"):
        assert "That is in 19 hours." in page.text(".content")
    # The new one is what the next answers are compared with.
    stub.once("GET", "api/requests/42", Answer(200, answer))
    reader.refresh()
    assert reader.notice() == ""


@pytest.mark.parametrize("group", range(4))
def test_a_part_that_changed(
    group: int, reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    for part in list(PARTS)[group::4]:
        fake.begin(part)
        check_part(part, reader, page, stub, fake)


def test_relative_times_alone(reader: Reader, page: Page, fake: RequestConsole) -> None:
    asked = fake.ask(steps=[TEST])
    reader.request(asked)
    page.js("document.querySelector('.settings-text').focus()")
    page.js("void (document.querySelector('.content > *').dataset.same = '1')")
    page.js("window.scrollTo(0, 200)")
    fake.now = "2026-12-22T19:00:00Z"
    reader.refresh()
    assert f"{WAITS} That is in 19 hours." in reader.section("State")
    assert reader.notice() == ""
    assert page.js("document.activeElement.matches('.settings-text')")
    assert page.js("document.querySelector('.content > *').dataset.same") == "1"
    assert page.js("scrollY") == 200


def test_the_state_of_the_source_of_a_confirmed_one(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """How it is stopped hangs on it, and is said for the source as it is now."""
    asked = fake.ask(steps=[ENABLE]).moved("running")
    row = fake.row("issue-tracker")
    row.state = "off"
    assert "Run the command" in reader.request(asked)
    row.state = "on"
    reader.refresh()
    assert "State of the source" not in page.text(".content")  # it would be old by now
    text = reader.section("State")
    assert "To stop it: Switch the source off. Open the source" in text
    assert "Run the command" not in text
    assert reader.notice() == ""
    row.name = "issue-tracker "  # but another name is another source for who reads it
    reader.refresh()
    assert reader.notice() == CHANGED


ENDS: list[tuple[str, str | None, str]] = [
    ("withdrawn", None, "The client took it back."),
    ("rejected", "operator-two", "Rejected by operator-two."),
    ("queued", "operator-two", "Confirmed by operator-two."),
    ("expired", None, "Nobody decided in time."),
]


def check_end(
    state: str, by: str | None, words: str, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    asked = fake.ask()
    reader.request(asked)
    row = fake.row("issue-tracker")
    row.schedule = "9 * * * *"
    reader.refresh()
    assert reader.notice() == CHANGED  # an outdated view too
    page.focus("button", SHOW_NOW)
    asked.moved(state, by)
    reader.refresh()
    assert reader.section("State").startswith(words)
    assert reader.notice() == OTHER
    assert not page.exists("button", SHOW_NOW)
    assert page.js("document.activeElement.tagName") == "H1"
    assert "Where the platform reads" not in reader.titles()


def test_another_state_is_shown_at_once(reader: Reader, page: Page, fake: RequestConsole) -> None:
    for state, by, words in ENDS:
        fake.begin(state)
        check_end(state, by, words, reader, page, fake)


def test_an_older_reading_is_not_used(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    asked = fake.ask()
    row = fake.row("issue-tracker")
    row.schedule = "8 * * * *"
    asked.digest = row.digest
    reader.request(asked)
    row.schedule = "9 * * * *"
    reader.refresh()
    old = stub.hold(
        "GET", "api/requests/42", Answer(200, {"now": fake.now, "request": asked.detail()})
    )
    page.tick()
    old.wait_arrived()
    row.schedule = "10 * * * *"
    page.click(SHOW_NOW)
    page.wait_text("10 * * * *")
    old.release()
    page.quiet()
    assert "10 * * * *" in page.text(".content")
    assert reader.notice() == ""
    # A click whose answer comes after another state: the state stays.
    row.schedule = "11 * * * *"
    reader.refresh()
    late = stub.hold(
        "GET", "api/requests/42", Answer(200, {"now": fake.now, "request": asked.detail()})
    )
    page.click(SHOW_NOW)
    late.wait_arrived()
    stub.forget()
    page.click(SHOW_NOW)  # one at a time
    page.quiet()
    assert stub.lines() == []
    asked.moved("withdrawn", None)
    reader.go("#/requests")
    reader.go("#/requests/42")
    late.release()
    page.quiet()
    assert "The client took it back." in page.text(".content")
    assert stub.lines().count(ONE) == 1


def test_a_state_that_comes_before_the_answer_to_the_click(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    asked = fake.ask(steps=[ENABLE]).moved("running")
    reader.catch_timers()
    reader.request(asked)
    asked.asker_off = True
    reader.five_seconds()
    page.wait_text(CHANGED)
    late = stub.hold(
        "GET", "api/requests/42", Answer(200, {"now": fake.now, "request": asked.detail()})
    )
    page.click(SHOW_NOW)
    late.wait_arrived()
    asked.moved("done", result=result(("enable", "done", None)))
    reader.five_seconds()
    page.wait_text("Done.")
    late.release()
    page.quiet()
    assert reader.section("State").startswith("Done.")
    assert reader.notice() == OTHER


def test_an_answer_to_the_click_that_comes_too_late(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """A reading of the five seconds that was sent after the click and came first: the click asks
    again, and what is shown is no older than it."""
    asked = fake.ask(steps=[ENABLE]).moved("running")
    reader.catch_timers()
    reader.request(asked)
    asked.asker_off = True
    reader.five_seconds()
    page.wait_text(CHANGED)
    old = {"now": fake.now, "request": copy.deepcopy(asked.detail())}
    late = stub.hold("GET", "api/requests/42", Answer(200, old))
    page.js(COUNTED_FETCHES)
    page.click(SHOW_NOW)
    late.wait_arrived()
    fake.row("issue-tracker").name = "issue-tracker-two"
    before = reads(stub)
    reader.five_seconds()
    reader.answered(1)  # all but the one that is held
    assert reads(stub) == before + 1
    late.release()
    page.wait("document.querySelector($0).textContent === ''", NOTICE)
    assert "issue-tracker-two" in page.text(".content")
    assert reads(stub) == before + 2


def test_the_state_of_the_source_is_shown(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """Else a change of it alone would show the same text again after the click."""
    asked = fake.ask(steps=[TEST])
    fake.row("issue-tracker").state = "draft"
    assert "State of the sourceDraft" in reader.request(asked)
    fake.row("issue-tracker").state = "on"
    reader.refresh()
    assert reader.notice() == CHANGED
    page.click(SHOW_NOW)
    page.wait_text("State of the source")
    page.wait("document.querySelector($0).textContent === ''", NOTICE)
    assert "State of the sourceOn" in page.text(".content")


def test_an_answer_that_fails(reader: Reader, page: Page, stub: Stub, fake: RequestConsole) -> None:
    fake.ask()
    stub.once("GET", "api/requests/42", Answer(503, {}))
    reader.go("#/requests/42")
    reader.refresh()
    assert stub.lines().count(ONE) == 1
    assert not page.exists(".content")
    page.click("Try again")
    page.wait_text(WAITS)
    assert not page.exists(".load-failure")
    text = page.text(".content")
    for _ in range(2):
        stub.once("GET", "api/requests/42", Answer(503, {}))
        reader.refresh()
    assert page.text(".content") == text
    assert reader.toasts() == ["Could not refresh. The data shown is from 2026-12-22 14:39 UTC."]
    fake.row("issue-tracker").schedule = "9 * * * *"
    reader.refresh()
    stub.once("GET", "api/requests/42", Answer(503, {}))
    page.click(SHOW_NOW)
    page.wait("document.querySelectorAll('#toasts .toast-text').length === 2")
    assert reader.notice() == CHANGED  # still outdated, and it can be asked for again
    page.click(SHOW_NOW)
    page.wait_text("9 * * * *")


def timers(page: Page) -> int:
    return int(page.js("window.follows.size"))


def reads(stub: Stub) -> int:
    return stub.lines().count(ONE)


def test_while_it_is_carried_out_it_is_read_every_five_seconds(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    reader.catch_timers()
    asked = fake.ask(steps=[TEST])
    reader.request(asked)
    assert timers(page) == 0
    asked.moved("queued")
    reader.refresh()
    assert timers(page) == 1
    asked.moved("running")
    stub.forget()
    assert reader.five_seconds() == 1
    page.wait_text("It is being carried out since")
    assert (reads(stub), timers(page)) == (1, 1)
    # One at a time.
    held = stub.hold("GET", "api/requests/42")
    reader.five_seconds()
    held.wait_arrived()
    reader.five_seconds()
    page.tick()
    page.quiet()
    assert reads(stub) == 2
    held.release()
    page.quiet()
    # Not while nobody can see it.
    page.js("Object.defineProperty(document, 'hidden', { value: true, configurable: true })")
    reader.five_seconds()
    page.quiet()
    assert reads(stub) == 2
    page.js("delete document.hidden")
    # One failure says so, and it goes on.
    stub.once("GET", "api/requests/42", Answer(503, {}))
    reader.five_seconds()
    page.wait("document.querySelector('#toasts .toast-text')")
    asked.moved("done", result=result(("test", "done", None)))
    assert reader.five_seconds() == 1
    page.wait_text("Done.")
    assert timers(page) == 0


@pytest.mark.parametrize("end", ["left", "signed out", "expired"])
def test_nothing_is_read_after_the_end(
    end: str, reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    reader.catch_timers()
    asked: Asked = fake.ask(steps=[TEST]).moved("running")
    reader.request(asked)
    assert timers(page) == 1
    if end == "left":
        reader.sources()
        assert timers(page) == 0
    elif end == "signed out":
        page.click("Sign out")
        assert timers(page) == 0
    else:
        stub.once("GET", "api/requests/42", Answer(401, {}))
        reader.five_seconds()
        page.wait("document.querySelector('dialog')?.open")
        stub.forget()
        reader.five_seconds()
        page.quiet()
        assert reads(stub) == 0
        page.fill("Operator token", stub.token)
        page.click("Sign in", "button")
        page.wait("!document.querySelector('dialog')")
        page.quiet()
        assert reads(stub) == 1  # after the sign-in, and then every five seconds again
        reader.five_seconds()
        page.quiet()
        assert reads(stub) == 2
