"""What the page says and does after each answer, and after none (criterion 6): in its own words, by
status and code. Each act is sent once and followed by a reading, whose answer is what is shown."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.console.decide_page.decider import (
    CARD,
    CHANGED,
    CLEARED,
    ERROR_WAITS,
    LINE,
    MISSING,
    UNSENT,
    WAITS,
    Decider,
    steps,
    two,
)
from tests.console.decide_page.test_offer import NO_ENTRY, NO_ENTRY_CONFIRM, NO_ENTRY_STORE, ready
from tests.console.decide_page.test_screen import ALL, GONE, OFF, ONE, show_now, snapshot
from tests.console.fake_requests import Asked, RequestConsole
from tests.console.page import Page
from tests.console.stub import Answer, Reply, Request, Stub, refusal

SERVERS = "The server's own words."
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
    assert [each for each in stub.lines() if "?" not in each] == [
        f"{method} {path}",
        f"GET {ONE}",
    ]
    assert len(stub.writes()) == 1


def after_all(fake: RequestConsole, answer: Answer) -> Callable[[Request], Answer]:
    """The server does it, and then this is the answer."""

    def done(request: Request) -> Answer:
        fake(request)
        return answer

    return done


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
    "taken away": (
        _not_stored,
        "This request or its source has changed. Nothing was confirmed.",
        MISSING,
    ),
    "credential_entry_off": (_no_entry, NO_ENTRY_CONFIRM, NO_ENTRY),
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
        assert found["fields"] == ("on" if code == "taken away" else None)
        assert person.notice() == ""  # filled anew, and not outdated
    if code == "changed":
        assert "9 * * * *" in page.text(".content")  # the source as it is now
    if code == "taken away":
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


@pytest.mark.parametrize("code", ["changed", "removed"])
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


@pytest.mark.parametrize("stored", [False, True], ids=["not stored", "stored"])
@pytest.mark.parametrize("count", [1, 2])
def test_the_server_cannot_store_now(
    count: int, stored: bool, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """It can fail after the value was put in place, so nobody knows."""
    if count == 2:
        fake.row("issue-tracker").settings = two()
    asked = fake.ask(steps=steps("key", "token") if count == 2 else steps("token"))
    person.shows(asked)
    answer = refusal(409, "credential_entry_off", SERVERS)
    stub.once("PUT", ".*/token", after_all(fake, answer) if stored else answer)
    for place in range(count):
        person.type("s3cret", place + 1, count)
    person.store()
    first = "Credential 1 of 2 is stored. Credential 2 of 2: " if count == 2 else ""
    person.says(f"{first}{NO_ENTRY_STORE}")
    assert "was not stored" not in page.visible_text()
    assert fake.row("issue-tracker").stored >= ({"console:token"} if stored else set())
    # A value that may be there counts as somebody else's: the view is outdated.
    known = page.text(".content")
    assert known.count("Stored just now") == (0 if stored else count - 1)  # the first of the two
    assert (person.notice() != "") is stored
    person.pass_()
    gone = {"reject": "on", "confirm": None, "fields": None, "why": NO_ENTRY}
    assert person.offered() == gone
    person.refresh()
    assert person.offered() == gone  # until the view is opened anew
    person.shows(asked)
    assert person.offered()["fields"] == "on"


# --- other refusals, and no answer ----------------------------------------------------------------

OTHERS: dict[str, tuple[Reply, str]] = {
    "an unknown code": (refusal(409, "odd", SERVERS), REFUSED),
    "invalid": (refusal(422, "invalid", SERVERS, "value"), REFUSED),
    "too large": (refusal(413, "too_large", SERVERS), REFUSED),
    "a refusal without a form": (Answer(400, b"<p>"), REFUSED),
}
NO_ANSWER = "No answer came."
ERROR = "The server had an error."
# What says nothing about whether it was done, and how the page begins to tell it.
NONE: dict[str, tuple[Answer, str]] = {
    "lost": (LOST, NO_ANSWER),
    "not JSON": (Answer(200, b"<html>"), NO_ANSWER),
    "another form": (Answer(200, {"number": 42}), NO_ANSWER),
    "500": (Answer(500, {}), ERROR),
    "502": (Answer(502, b"<p>"), ERROR),
    "503": (Answer(503, {}), ERROR),
    "503 with a code of its own": (refusal(503, "not_ready", SERVERS), ERROR),
    "503 with the code of a refusal": (refusal(503, "changed", SERVERS), ERROR),
    "503 for the entry": (refusal(503, "credential_entry_off", SERVERS), ERROR),
    "504": (Answer(504, b""), ERROR),
}
UNTRUE = (NOT_STORED, "Nothing was confirmed", "Nothing was rejected", SERVERS)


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
    for case, (answer, begins) in NONE.items():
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
        assert person.line() == f"{begins} {WORDS[act]}"
        assert not any(words in page.visible_text() for words in UNTRUE)
        person.pass_()
        assert person.offered() == OFF
        gate.release()
        person.says(f"{begins} It still waits.")
        once(person, stub, act)
        person.pass_()
        assert person.offered() == ALL
        assert asked.state == "waiting"
        assert "Stored just now" not in page.visible_text()


def test_a_token_that_was_not_judged_in_time_ends_no_session_here(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """The answer of the operator check (M12-103). The page cannot tell it from a 503 after the act
    was done, so it says that it may have been; the reading after it then tells."""
    asked = ready(fake)
    person.shows(asked)
    stub.once("POST", ".*", Answer(503, {"detail": "unavailable"}))
    press(person, "confirm")
    person.says(f"{ERROR} It still waits.")
    assert not page.exists(".sign-in")
    person.pass_()
    press(person, "confirm")
    page.wait_text("is confirmed.")
    assert asked.state == "queued"
    assert not page.exists(".sign-in")


@pytest.mark.parametrize(("act", "state"), [("confirm", "queued"), ("reject", "rejected")])
def test_no_answer_although_it_was_done(
    act: str, state: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    for case, (answer, begins) in NONE.items():
        fake.begin(case)
        asked = ready(fake)
        person.shows(asked)
        stub.once("POST", ".*", after_all(fake, answer))
        press(person, act)
        person.says(f"{begins} This is how the request stands now.")
        once(person, stub, act)
        assert asked.state == state
        assert person.offered() == GONE
        by = {"queued": "Confirmed by operator.", "rejected": "Rejected by operator."}[state]
        assert person.section("State").startswith(by)


def test_a_credential_that_is_missing(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """``not_ready``: nothing else has changed, so what stands here stays."""
    person.shows(ready(fake))
    stub.once("POST", ".*/confirm", refusal(409, "not_ready", SERVERS))
    person.confirm()
    person.says("A credential is missing.")
    person.pass_()
    assert (person.notice(), person.offered()) == ("", ALL)


def test_no_answer_although_the_value_was_stored(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """The page cannot know which value is there."""
    for case, (answer, begins) in NONE.items():
        fake.begin(case)
        person.shows(fake.ask())
        stub.once("PUT", ".*", after_all(fake, answer))
        person.type("s3cret")
        person.store()
        person.says(f"{begins} It still waits.")
        show_now(person)
        text = page.text(".request-fields")
        assert "Stored earlier. Nobody has approved it for these settings" in text
        assert "Stored just now" not in text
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
    stub.once("POST", ".*", after_all(fake, LOST))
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
    person.says(ERROR_WAITS)
    person.pass_()
    assert person.offered() == {"reject": "on", "confirm": None, "fields": None, "why": CHANGED}
    assert "another" not in page.text(".content")
    show_now(person)
    assert "another" in page.text(".content")


def test_a_credential_that_is_stored_elsewhere(
    person: Decider, page: Page, fake: RequestConsole, stub: Stub
) -> None:
    """Not by an act of this page: outdated, also after a "Store" that did nothing."""
    asked = fake.ask(since={"console:token": "same"})
    person.shows(asked)
    stub.once("POST", ".*", Answer(503, {}))
    fake.row("issue-tracker").stored = {"console:token"}
    person.reject()
    person.says(ERROR_WAITS)
    assert person.offered()["why"] == CHANGED
    fake.row("issue-tracker").stored = set()
    person.shows(asked)
    fake.row("issue-tracker").stored = {"console:token"}
    stub.once("PUT", ".*", Answer(503, {}))
    person.type("s3cret")
    person.store()
    person.says(ERROR_WAITS)
    assert person.offered()["why"] == CHANGED
    show_now(person)
    person.pass_()
    assert person.offered() == ALL


# --- several values -------------------------------------------------------------------------------


def ask_two(fake: RequestConsole) -> Asked:
    fake.row("issue-tracker").settings = two()
    return fake.ask(steps=steps("key", "token"))


@pytest.mark.parametrize("answer", [LOST, Answer(503, {})], ids=["lost", "503"])
def test_no_answer_to_a_second_value(
    answer: Answer, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """This view stored the first one. Which of the two is there now nobody knows, also when the
    time since when one is stored has not moved."""
    person.shows(fake.ask())
    person.type("the first")
    person.store()
    person.says("The credential is stored.")
    assert "Stored just now" in page.text(".request-fields")
    person.pass_()
    person.type("the second")
    stub.once("PUT", ".*", answer)
    person.store()
    person.says(WAITS if answer is LOST else ERROR_WAITS)
    text = page.text(".content") + page.text(".request-fields")
    assert "Stored just now" not in text
    assert text.count("Stored earlier. Nobody has approved it for these settings") == 2


@pytest.mark.parametrize("width", [1280, 768, 360])
def test_the_place_of_the_longest_words(
    width: int, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    page.size(width, 900)
    person.shows(ask_two(fake))
    height = "document.querySelector('.decide .notice').offsetHeight"
    before = page.js(height)
    stub.once("PUT", ".*/token", refusal(409, "credential_entry_off", SERVERS))
    person.type("one", 1, 2)
    person.type("two", 2, 2)
    person.store()
    person.says(f"Credential 1 of 2 is stored. Credential 2 of 2: {NO_ENTRY_STORE}")
    assert page.js(height) == before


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


def test_an_error_at_the_second_of_two(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    person.shows(ask_two(fake))
    stub.once("PUT", ".*/token", Answer(503, {}))
    after = stub.hold("GET", ONE)
    person.type("one", 1, 2)
    person.type("two", 2, 2)
    person.store()
    after.wait_arrived()
    page.quiet()
    assert person.line() == (
        f"Credential 1 of 2 is stored. Credential 2 of 2: {ERROR} {WORDS['store']}"
    )
    after.release()
    person.says(ERROR_WAITS)
    assert page.texts(".request-fields .hint").count("Stored just now, for these settings.") == 1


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
