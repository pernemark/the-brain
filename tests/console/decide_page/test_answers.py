"""What the page says and does after each answer, and after none (criterion 6): in its own words, by
status and code. Each act is sent once and followed by a reading, whose answer is what is shown."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.console.decide_page.decider import (
    CARD,
    CHANGED,
    CLEARED,
    LINE,
    MISSING,
    UNSENT,
    WAITS,
    Decider,
    steps,
    two,
)
from tests.console.decide_page.test_offer import NO_ENTRY, ready
from tests.console.decide_page.test_screen import ALL, GONE, OFF, ONE, show_now, snapshot
from tests.console.fake_requests import Asked, RequestConsole
from tests.console.page import Page
from tests.console.stub import Answer, Reply, Stub, refusal

SERVERS = "The server's own words."
NOT_READY = "The service is not ready. Try again in a moment."
REFUSED = "The server refused the request."
NOT_READ = "The request could not be read again."
WORDS = {"confirm": "The request may have been confirmed.",
         "reject": "The request may have been rejected.",
         "store": "The value may have been stored."}  # fmt: skip
NOT_STORED = "This value was not stored."
LOST = Answer(drop=True)
# Everything that somebody was told since: each text of the line that a screen reader reads.
TOLD = """
(() => { window.told = []; const line = document.querySelector($0);
  new MutationObserver(() => window.told.push(line.textContent))
    .observe(line, { childList: true, characterData: true, subtree: true }); })()
"""


def press(person: Decider, act: str) -> None:
    {"store": person.store, "confirm": person.confirm, "reject": person.reject}[act]()


def told(page: Page) -> list[str]:
    return [each for each in page.js("window.told") if each != ""]


def once(person: Decider, stub: Stub, act: str) -> None:
    """The act was sent once, and the request was read once after it."""
    path = person.stub.writes()[0].path
    assert path.endswith({"store": "/credentials/token"}.get(act, f"/{act}"))
    method = "PUT" if act == "store" else "POST"
    assert [each for each in stub.lines() if each != "GET api/requests?state=waiting"][:2] == [
        f"{method} {path}",
        f"GET {ONE}",
    ]
    assert len(stub.writes()) == 1


# --- what the server refuses, by its own rules ----------------------------------------------------


def _elsewhere(asked: Asked, fake: RequestConsole) -> None:
    fake.row("issue-tracker").schedule = "9 * * * *"


def _removed(asked: Asked, fake: RequestConsole) -> None:
    row = fake.row("issue-tracker")
    row.state, row.removed_at = "removed", "2026-12-22T14:30:00Z"


def _asker_off(asked: Asked, fake: RequestConsole) -> None:
    asked.asker_off = True


def _expired(asked: Asked, fake: RequestConsole) -> None:
    asked.moved("expired", None)


def _decided(asked: Asked, fake: RequestConsole) -> None:
    asked.moved("queued", "operator-two")


def _not_stored(asked: Asked, fake: RequestConsole) -> None:
    fake.row("issue-tracker").stored = set()


def _no_entry(asked: Asked, fake: RequestConsole) -> None:
    fake.entry = False


CANNOT = "This request cannot be confirmed."
REFUSALS: dict[str, tuple[Callable[[Asked, RequestConsole], None], str, str | None]] = {
    # What changed before the click, what is said, and what stands in the place of "Confirm" then.
    "changed": (
        _elsewhere,
        "This request or its source has changed. Nothing was confirmed.",
        CANNOT,
    ),
    "removed": (_removed, "The source was removed. Nothing was confirmed.", CANNOT),
    "asker_off": (
        _asker_off,
        "The client that asked for this is switched off. Nothing was confirmed.",
        "This request cannot be confirmed while it is.",
    ),
    "expired": (_expired, "This request is too old. Nothing was done.", None),
    "already_decided": (_decided, "This request was decided already.", None),
    "not_ready": (_not_stored, "A credential is missing.", MISSING),
    "credential_entry_off": (_no_entry, NO_ENTRY, NO_ENTRY),
}


@pytest.mark.parametrize("code", REFUSALS)
def test_a_refusal_of_a_confirmation(
    code: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    prepare, words, why = REFUSALS[code]
    asked = ready(fake)
    person.shows(asked)
    page.js(TOLD, LINE)
    prepare(asked, fake)
    person.confirm()
    person.says(words)
    once(person, stub, "confirm")
    assert told(page) == [words]
    assert "The server's own words" not in page.visible_text()
    person.pass_()
    found = person.offered()
    if why is None:
        assert found == GONE
        assert "confirmed" not in person.line()
        by = "Confirmed by operator-two." if code == "already_decided" else "Nobody decided"
        assert person.section("State").startswith(by)
        assert person.notice() == ""  # it is said once, by the line of the act
    else:
        assert found["confirm"] is None
        assert str(found["why"]).endswith(why)
        assert found["reject"] == "on"
        assert found["fields"] == ("on" if code == "not_ready" else None)
        assert person.notice() == ""  # filled anew, and not outdated
    if code == "changed":
        assert "9 * * * *" in page.text(".content")  # the source as it is now
    if code == "not_ready":
        person.type("s3cret")
        person.store()
        person.says("The credential is stored.")
        person.pass_()
        person.confirm()
        person.says("Request 42 is confirmed.")
    if code == "credential_entry_off":
        fake.entry = True
        person.refresh()
        assert person.offered()["why"] == NO_ENTRY  # until the view is opened anew
        person.shows(asked)
        assert person.offered() == ALL


@pytest.mark.parametrize("code", ["expired", "already_decided"])
def test_a_refusal_of_a_rejection(
    code: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    prepare, words, _ = REFUSALS[code]
    asked = ready(fake)
    person.shows(asked)
    person.type("x")
    person.pass_()
    prepare(asked, fake)
    person.reject()
    person.says(f"{words} {CLEARED}")
    once(person, stub, "reject")
    assert person.offered() == GONE


@pytest.mark.parametrize("code", ["changed", "removed", "credential_entry_off"])
def test_a_refusal_of_a_value(
    code: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    prepare, words, why = REFUSALS[code]
    asked = fake.ask()
    person.shows(asked)
    prepare(asked, fake)
    person.type("s3cret")
    person.store()
    person.says(words.removesuffix(" Nothing was confirmed.") + f" {NOT_STORED}")
    once(person, stub, "store")
    found = person.offered()
    assert found["fields"] is None
    assert str(found["why"]).endswith(str(why))
    assert person.notice() == ""


# --- other refusals, and no answer ----------------------------------------------------------------

OTHERS: dict[str, tuple[Reply, str]] = {
    "503": (Answer(503, {}), NOT_READY),
    "503 with words": (refusal(503, "not_ready", SERVERS), NOT_READY),
    "an unknown code": (refusal(409, "odd", SERVERS), REFUSED),
    "invalid": (refusal(422, "invalid", SERVERS, "value"), REFUSED),
    "too large": (refusal(413, "too_large", SERVERS), REFUSED),
    "a refusal without a form": (Answer(400, b"<p>"), REFUSED),
}
NONE: dict[str, Reply] = {
    "lost": LOST,
    "not JSON": Answer(200, b"<html>"),
    "another form": Answer(200, {"number": 42}),
    "an error of the server": Answer(500, {}),
    "an error on the way": Answer(504, b""),
}


@pytest.mark.parametrize("act", ["confirm", "reject", "store"])
def test_another_refusal_changes_nothing(
    act: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    for case, (answer, words) in OTHERS.items():
        fake.begin(case)
        person.shows(ready(fake))
        page.js(TOLD, LINE)
        if act == "store":
            person.type("s3cret")
            person.pass_()
            words = f"{words} {NOT_STORED}"
        gate = stub.hold("GET", ONE)
        stub.once("PUT" if act == "store" else "POST", ".*", answer)
        press(person, act)
        gate.wait_arrived()
        person.pass_()
        assert person.offered() == OFF  # nothing before the reading
        gate.release()
        person.says(words)
        assert told(page) == [words]
        once(person, stub, act)
        person.pass_()
        assert person.offered() == ALL
        assert person.typed() == [""]
        assert SERVERS not in page.visible_text()


@pytest.mark.parametrize("act", ["confirm", "reject", "store"])
def test_no_answer_and_it_still_waits(
    act: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    for case, answer in NONE.items():
        fake.begin(case)
        asked = ready(fake)
        person.shows(asked)
        if act == "store":
            person.type("s3cret")
            person.pass_()
        gate = stub.hold("GET", ONE)
        stub.once("PUT" if act == "store" else "POST", ".*", answer)
        press(person, act)
        gate.wait_arrived()
        page.quiet()
        assert person.line() == f"No answer came. {WORDS[act]}"
        person.pass_()
        assert person.offered() == OFF
        gate.release()
        person.says(WAITS)
        once(person, stub, act)
        person.pass_()
        assert person.offered() == ALL
        assert asked.state == "waiting"
        assert "Stored just now" not in page.visible_text()


@pytest.mark.parametrize(("act", "state"), [("confirm", "queued"), ("reject", "rejected")])
def test_no_answer_although_it_was_done(
    act: str, state: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    asked = ready(fake)
    person.shows(asked)

    def lost(request: Any) -> Answer:
        fake(request)
        return LOST

    stub.once("POST", ".*", lost)
    press(person, act)
    person.says("No answer came. This is how the request stands now.")
    once(person, stub, act)
    assert asked.state == state
    assert person.offered() == GONE
    by = {"queued": "Confirmed by operator.", "rejected": "Rejected by operator."}[state]
    assert person.section("State").startswith(by)


def test_no_answer_although_the_value_was_stored(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """The page cannot know which value is there."""
    person.shows(fake.ask())

    def lost(request: Any) -> Answer:
        fake(request)
        return LOST

    stub.once("PUT", ".*", lost)
    person.type("s3cret")
    person.store()
    person.says(WAITS)
    text = page.text(".request-fields")
    assert "Stored earlier. Nobody has approved it for these settings" in text
    assert "Stored just now" not in text
    assert person.notice() == ""
    person.pass_()
    assert person.offered() == ALL
    assert page.exists(f"{CARD} .hold")
    person.type("s3cret")  # typed again: now the page knows
    person.store()
    person.says("The credential is stored.")
    assert "Stored just now" in page.text(".request-fields")
    assert not page.exists(f"{CARD} .hold")


def test_a_second_click_when_the_first_was_done(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """The answer was lost, and a reading of before still waits: the server decides once."""
    asked = ready(fake)
    person.shows(asked)
    before = snapshot(asked, fake)

    def lost(request: Any) -> Answer:
        fake(request)
        return LOST

    stub.once("POST", ".*", lost)
    stub.once("GET", ONE, before)
    person.confirm()
    person.says(WAITS)
    person.pass_()
    person.confirm()
    person.says("This request was decided already.")
    assert person.verbs() == ["POST confirm", "POST confirm"]
    assert person.offered() == GONE
    assert person.section("State").startswith("Confirmed by operator.")


@pytest.mark.parametrize("act", ["confirm", "reject", "store"])
def test_the_reading_after_it_fails_too(
    act: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    done = {"confirm": "Request 42 is confirmed.", "reject": "Request 42 is rejected.",
            "store": "The credential is stored."}[act]  # fmt: skip
    for case, answer in {"done": None, "lost": LOST}.items():
        for again in ("the button", "the refresh"):
            fake.begin((case, again))
            person.shows(ready(fake))
            if act == "store":
                person.type("s3cret")
                person.pass_()
            words = done if answer is None else f"No answer came. {WORDS[act]}"
            if answer is not None:
                stub.once("PUT" if act == "store" else "POST", ".*", answer)
            stub.once("GET", ONE, Answer(503, {}))
            press(person, act)
            person.says(f"{words} {NOT_READ}")
            for _ in range(2):
                person.pass_()
                assert person.offered() == OFF
                stub.once("GET", ONE, LOST)
                if again == "the button":
                    page.click("Read again", "button")
                    page.wait("!document.querySelector('.decide [aria-busy=true]')")
                    page.quiet()
                else:
                    person.refresh()
                assert person.line() == f"{words} {NOT_READ}"
            page.click("Read again", "button") if again == "the button" else person.refresh()
            person.says(done if answer is None else WAITS)
            assert not page.exists("button", "Read again")
            person.pass_()
            assert person.offered() == (ALL if act == "store" or answer is not None else GONE)
            assert len(stub.writes()) == 1
            page.js("document.querySelectorAll('.toast button').forEach(e => e.click())")


# --- a request that is not there ------------------------------------------------------------------


@pytest.mark.parametrize("act", ["confirm", "reject"])
def test_a_request_that_is_gone(
    act: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    person.shows(ready(fake))
    fake.asked.clear()
    press(person, act)
    person.says("There is no such request.")
    assert person.offered() == OFF
    page.click("Show all requests", "button")
    page.wait("location.hash === '#/requests'")


def test_a_source_that_is_gone(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    person.shows(fake.ask())
    stub.once("PUT", ".*", refusal(404, "not_found", SERVERS))
    person.type("s3cret")
    person.store()
    person.says(f"There is no such source. {NOT_STORED}")
    person.pass_()
    assert person.offered()["fields"] == "on"


# --- what the reading does (amendment 5, point 4) -------------------------------------------------


@pytest.mark.parametrize("act", ["confirm", "reject", "store"])
def test_a_change_that_comes_with_a_refusal(
    act: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """Nobody confirms something else than he has read."""
    asked = ready(fake)
    person.shows(asked)
    if act == "store":
        person.type("s3cret")
        person.pass_()
    stub.once("PUT" if act == "store" else "POST", ".*", Answer(503, {}))
    row = fake.row("issue-tracker")
    row.settings = {**row.settings, "note": "another"}
    asked.digest = row.digest  # it could be confirmed
    press(person, act)
    person.says(NOT_READY + (f" {NOT_STORED}" if act == "store" else ""))
    person.pass_()
    assert person.offered() == {"reject": "on", "confirm": None, "fields": None, "why": CHANGED}
    assert "another" not in page.text(".content")
    show_now(person)
    assert "another" in page.text(".content")


def test_a_credential_that_is_stored_elsewhere(
    person: Decider, page: Page, fake: RequestConsole, stub: Stub
) -> None:
    """Not by an act of this page: outdated. After "Store", also one that was refused, it is not."""
    asked = fake.ask(since={"console:token": "same"})
    person.shows(asked)
    stub.once("POST", ".*", Answer(503, {}))
    fake.row("issue-tracker").stored = {"console:token"}
    person.reject()
    person.says(NOT_READY)
    assert person.offered()["why"] == CHANGED
    fake.row("issue-tracker").stored = set()
    person.shows(asked)
    fake.row("issue-tracker").stored = {"console:token"}
    stub.once("PUT", ".*", Answer(503, {}))
    person.type("s3cret")
    person.store()
    person.says(f"{NOT_READY} {NOT_STORED}")
    assert person.notice() == ""
    person.pass_()
    assert person.offered() == ALL


# --- several values -------------------------------------------------------------------------------


def ask_two(fake: RequestConsole) -> Asked:
    fake.row("issue-tracker").settings = two()
    return fake.ask(steps=steps("key", "token"))


def test_the_second_of_two_is_refused(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    person.shows(ask_two(fake))
    stub.once("PUT", ".*/token", refusal(422, "invalid", SERVERS, "value"))
    person.type("one", 1, 2)
    person.type("two", 2, 2)
    person.store()
    person.says(f"Credential 1 of 2 is stored. Credential 2 of 2: {REFUSED} {NOT_STORED}")
    assert person.typed() == ["", ""]
    assert fake.row("issue-tracker").stored == {"console:key"}
    person.pass_()
    assert person.offered() == {**ALL, "confirm": None, "why": MISSING}
    assert person.verbs() == ["PUT credentials/key", "PUT credentials/token"]
    assert page.texts(".request-fields .hint").count("Stored just now, for these settings.") == 1
    person.type("two", 2, 2)
    person.store()
    person.says("Credential 2 of 2 is stored.")
    person.pass_()
    assert person.offered() == ALL


def test_the_first_of_two_is_refused(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """Nothing further is sent. The other one stays in its field, but not after a change."""
    asked = ask_two(fake)
    person.shows(asked)
    stub.once("PUT", ".*/key", refusal(422, "invalid", SERVERS, "value"))
    person.type("one", 1, 2)
    person.type("two", 2, 2)
    person.store()
    person.says(f"Credential 1 of 2: {REFUSED} {NOT_STORED}")
    assert person.verbs() == ["PUT credentials/key"]
    assert person.typed() == ["", "two"]
    person.pass_()
    assert person.offered()["why"] == UNSENT
    stub.once("PUT", ".*/key", refusal(409, "changed", SERVERS))
    person.type("one", 1, 2)
    person.store()
    person.says(
        "Credential 1 of 2: This request or its source has changed. This value was not stored. "
        + CLEARED
    )
    assert person.typed() == ["", ""]
