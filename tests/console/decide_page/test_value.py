"""A value that somebody types is sent once and is nowhere else (criterion 4), and leaving the view
or the session ends everything (criterion 11)."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from tests.console.decide_page.decider import CLEARED, WAITS, Decider, steps, two
from tests.console.decide_page.test_answers import LOST, WORDS, after_all
from tests.console.decide_page.test_offer import ready
from tests.console.decide_page.test_screen import ALL, CHANGED_CONFIRM, GONE, OFF, ONE, show_now
from tests.console.fake import Row
from tests.console.fake_requests import RequestConsole
from tests.console.page import Page
from tests.console.request_page.reader import NOTICE
from tests.console.stub import TOKEN, Answer, Reply, Stub, refusal
from tests.console.test_leaving import hide
from tests.console.test_sign_in import everywhere

VALUE = "synthetic-credential-5b1e07"
FIELD = "Credential 1 of 1"
PUT = "api/sources/[^/]+/credentials/token"
SIGN_IN = "document.querySelector('dialog .sign-in')"


def nowhere(page: Page) -> None:
    """Not in the document, its attributes and fields, the storage, the address, the history, the
    messages, the log, what a screen reader has."""
    assert VALUE not in everywhere(page)
    assert VALUE not in json.dumps(page.tree())
    assert page.js("(window.kept?.value ?? '') === ''")


def keep(page: Page) -> None:
    """The field itself, also when it is not in the page any more."""
    page.js("(() => { window.kept = document.querySelector('.request-fields .secret'); })()")


def sent_once(stub: Stub, method: str = "PUT") -> None:
    """In the body of one request, and in no header and no address."""
    holding = [request for request in stub.requests if VALUE in request.body.decode()]
    assert [(each.method, each.json["value"]) for each in holding] == [(method, VALUE)]
    assert not any(VALUE in json.dumps(each.headers) + each.path for each in stub.requests)


ANSWERS: dict[str, Reply | None] = {
    "200": None,
    "changed": refusal(409, "changed", f"No {VALUE}."),
    "removed": refusal(409, "removed", f"No {VALUE}."),
    "credential_entry_off": refusal(409, "credential_entry_off", f"No {VALUE}."),
    "invalid": refusal(422, "invalid", f"No {VALUE}.", "value"),
    "not_found": refusal(404, "not_found", f"No {VALUE}."),
    "403": refusal(403, "forbidden", f"No {VALUE}."),
    "503": refusal(503, "not_ready", f"No {VALUE}."),
    "500": Answer(500, VALUE.encode()),
    "not JSON": Answer(200, VALUE.encode()),
    "lost": LOST,
}


@pytest.mark.parametrize("group", range(3))
def test_the_value_is_in_one_request_alone(
    group: int, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    for case in list(ANSWERS)[group::3]:
        fake.begin(case)
        person.shows(fake.ask())
        keep(page)
        person.type(VALUE)
        # While it is typed: in the field alone, which a screen reader reads as it is.
        assert VALUE not in page.js("document.documentElement.outerHTML")
        assert VALUE not in page.visible_text()
        holding = [node for node in page.tree() if VALUE in json.dumps(node)]
        assert {node["role"] for node in holding} <= {"textbox", "StaticText", "InlineTextBox"}
        gate = stub.hold("PUT", PUT, ANSWERS[case])
        after = stub.hold("GET", ONE)
        person.store()
        gate.wait_arrived()
        nowhere(page)
        gate.release()
        after.wait_arrived()
        page.quiet()
        nowhere(page)
        after.release()
        page.wait("!document.querySelector('.decide [aria-busy=true]')")
        page.quiet()
        nowhere(page)
        sent_once(stub)
        person.go("#/requests")
        nowhere(page)


def test_nothing_comes_out_of_the_field(person: Decider, page: Page, fake: RequestConsole) -> None:
    person.shows(fake.ask())
    person.type(VALUE)
    page.js("document.activeElement.select()")
    for kind in ("copy", "cut"):
        page.js("(() => { window.data = null; document.addEventListener($0, (e) => {"
                " window.data = e.defaultPrevented; }, { once: true });"
                " document.execCommand($0); })()", kind)  # fmt: skip
        assert page.js("window.data") is True
        assert person.typed() == [VALUE]
    assert page.js("!document.activeElement.dispatchEvent("
                   "new DragEvent('dragstart', { cancelable: true }))")  # fmt: skip
    # Undoing does not bring back what was taken out of it.
    keep(page)
    person.store()
    person.says("The credential is stored.")
    page.js("(() => { document.querySelector('.secret').focus();"
            " document.execCommand('undo'); })()")  # fmt: skip
    nowhere(page)


BAD = {
    "''": "Enter a value.",
    "' \\n\\t '": "This value is only blanks.",
    "'a\\u0000b'": "This value holds a character that cannot be stored.",
    "'a\\ud800b'": "This value holds a broken character.",
    "'\\u00e5'.repeat(32768) + 'a'": "This value is too long: at most 65536 bytes.",
}


def test_a_value_that_cannot_be_stored(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    person.shows(fake.ask())
    for script, words in BAD.items():
        page.js(f"(() => {{ const e = document.querySelector('.secret'); e.value = {script};"
                " e.dispatchEvent(new Event('input')); })()")  # fmt: skip
        person.store()
        page.quiet()
        assert page.texts(".request-fields .field-error") == [words]
        assert page.js("document.activeElement === document.querySelector('.secret')")
        assert person.sent() == []
    for script, value in (("'\\u00e5'.repeat(32768)", "\u00e5" * 32768), ("'a'", "a")):
        page.js(f"(() => {{ const e = document.querySelector('.secret'); e.value = {script};"
                " e.dispatchEvent(new Event('input')); })()")  # fmt: skip
        person.store()
        person.says("The credential is stored.")
        assert person.sent()[-1][1]["value"] == value
        assert page.texts(".request-fields .field-error") == []


# --- leaving --------------------------------------------------------------------------------------


def _list(person: Decider) -> None:
    person.go("#/requests")


def _other(person: Decider) -> None:
    person.go("#/requests/43")


def _sign_out(person: Decider) -> None:
    person.page.click("Sign out")
    person.page.wait("document.querySelector('.sign-in')")


def _put_away(person: Decider) -> None:
    hide(person.page)
    person.page.wait("document.querySelector('.sign-in')")


LEAVING: dict[str, Callable[[Decider], None]] = {
    "the list": _list,
    "another request": _other,
    "sign out": _sign_out,
    "put away": _put_away,
}


@pytest.mark.parametrize("how", LEAVING)
def test_what_was_typed_is_gone(
    how: str, person: Decider, page: Page, fake: RequestConsole
) -> None:
    person.shows(fake.ask())
    fake.ask()
    keep(page)
    person.type(VALUE)
    LEAVING[how](person)
    nowhere(page)
    assert person.sent() == []
    if how == "another request":
        assert person.typed() == [""]


@pytest.mark.parametrize("how", LEAVING)
@pytest.mark.parametrize("act", ["store", "confirm", "reject"])
def test_leaving_while_something_is_sent(
    act: str, how: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """No later step is sent, and nothing of the old view appears in the next one."""
    row = fake.row("issue-tracker")
    asked = ready(fake)
    if act == "store":
        row.settings = two()
        asked.steps, asked.digest = steps("key", "token"), row.digest
    fake.ask("eng-wiki", steps=[{"action": "enable"}])
    person.shows(asked)
    if act == "store":
        person.type("one", 1, 2)
        person.type("two", 2, 2)
        person.pass_()
    gate = stub.hold("PUT" if act == "store" else "POST", ".*")
    keep(page)
    {"store": person.store, "confirm": person.confirm, "reject": person.reject}[act]()
    gate.wait_arrived()
    LEAVING[how](person)
    stub.forget()
    before = page.text("#main")
    gate.release()
    page.quiet()
    person.pass_(5000)
    page.quiet()
    assert stub.writes() == []
    assert f"GET {ONE}" not in stub.lines()
    assert page.text("#main") == before
    assert "42" not in (page.text(".decide") if how == "another request" else "")
    assert page.js("window.kept.value") == ""


# --- the end of the session -----------------------------------------------------------------------


def sign_in_again(person: Decider, over: bool = True) -> None:
    """``over`` is false when the reading after it ends the session again."""
    page = person.page
    page.js("(() => { document.querySelector('dialog').before_ = true; })()")
    page.fill("Operator token", TOKEN)
    page.click("Sign in", "dialog button")
    page.wait("!document.querySelector('dialog')" if over
              else "document.querySelector('dialog')?.before_ === undefined"
                   " && document.querySelector('dialog .sign-in')")  # fmt: skip


@pytest.mark.parametrize("act", ["store", "confirm", "reject", "nothing"])
def test_the_session_ends(
    act: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """After the sign-in over the view the request is read again, and nothing is repeated."""
    row = fake.row("issue-tracker")
    row.settings = two()
    row.stored = {"console:key", "console:token"}
    person.shows(fake.ask(steps=steps("key", "token"),
                          since={"console:key": "same", "console:token": "same"}))  # fmt: skip
    keep(page)
    if act in ("store", "nothing"):
        person.type(VALUE, 1, 2)
        person.type("other", 2, 2)
        person.pass_()
    if act == "nothing":
        stub.once("GET", ONE, Answer(401, {}))
        page.tick()
    else:
        stub.once("PUT" if act == "store" else "POST", ".*", Answer(401, {}))
        {"store": person.store, "confirm": person.confirm, "reject": person.reject}[act]()
    page.wait(SIGN_IN)
    page.quiet()
    writes = len(stub.writes())
    assert writes == (0 if act == "nothing" else 1)
    nowhere(page)
    assert person.typed() == ["", ""]
    assert person.line() == (CLEARED if act in ("store", "nothing") else "")
    person.pass_()
    assert person.offered() == OFF
    gate = stub.hold("GET", ONE)
    sign_in_again(person)
    gate.wait_arrived()
    person.pass_()
    assert person.offered() == OFF  # until that reading works
    gate.release()
    page.wait("document.querySelector('.request-fields .primary').ariaDisabled !== 'true'")
    person.pass_()
    page.quiet()
    assert person.offered() == ALL
    assert len(stub.writes()) == writes


NO_ANSWER = "No answer came."
# An act, what became of it, what is said of it over the sign-in, and what after the reading.
OVER: dict[str, tuple[str, Reply | None, str, str]] = {
    "stored": ("store", None, "The credential is stored.", "The credential is stored."),
    "stored, no answer": ("store", LOST, f"{NO_ANSWER} {WORDS['store']}", WAITS),
    "confirmed": ("confirm", None, "Request 42 is confirmed.", "Request 42 is confirmed."),
    "no answer": ("confirm", LOST, f"{NO_ANSWER} {WORDS['confirm']}", WAITS),
    "changed": ("confirm", refusal(409, "changed", "x"), CHANGED_CONFIRM, CHANGED_CONFIRM),
    "typed": ("reject", LOST, f"{NO_ANSWER} {WORDS['reject']} {CLEARED}", f"{WAITS} {CLEARED}"),
}


@pytest.mark.parametrize("times", [1, 2])
def test_the_session_ends_at_the_reading_after_an_act(
    times: int, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """What became of the act is said after the sign-in too, and it is not taken for a change by
    somebody else."""
    for case, (act, answer, before, afterwards) in OVER.items():
        fake.begin(case)
        asked = fake.ask() if act == "store" else ready(fake)
        person.shows(asked)
        if case == "changed":
            asked.asked_at = "2026-12-22T14:00:01Z"
        if act == "store" or case == "typed":
            person.type("s3cret")
            person.pass_()
        if answer is not None:
            method = "PUT" if act == "store" else "POST"
            stub.once(method, ".*", after_all(fake, LOST) if act == "store" else answer)
        stub.once("GET", ONE, Answer(401, {}))
        {"store": person.store, "confirm": person.confirm, "reject": person.reject}[act]()
        page.wait(SIGN_IN)
        for more in range(times):
            page.quiet()
            assert person.line() == before, case
            person.pass_()
            assert "on" not in person.offered().values(), case
            if more + 1 < times:
                stub.once("GET", ONE, Answer(401, {}))
                sign_in_again(person, over=False)
        sign_in_again(person)
        person.says(afterwards)
        if case == "stored, no answer":  # it may be anybody's value
            show_now(person)
        assert page.text(NOTICE) == "", case
        person.pass_()
        assert person.offered() == (GONE if case == "confirmed" else ALL), case
        assert ("Stored just now" in page.text(".content")) == (case == "stored"), case
        assert len(stub.writes()) == 1, case


def test_the_reading_after_the_sign_in_fails(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    person.shows(ready(fake))
    stub.once("GET", ONE, Answer(401, {}))
    page.tick()
    page.wait(SIGN_IN)
    stub.once("GET", ONE, Answer(503, {}))
    sign_in_again(person)
    person.says("The request could not be read again.")
    person.pass_()
    assert person.offered() == OFF
    page.click("Read again", "button")
    person.says("")
    person.pass_()
    assert person.offered() == ALL


def test_the_sign_in_over_the_other_views(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """They have nothing that is read again."""
    row: Row = fake.row("eng-wiki")
    for hash_ in ("#/requests", f"#/sources/{row.id}", f"#/sources/{row.id}/edit"):
        person.go(hash_)
        stub.once("GET", "api/.*", Answer(401, {}))
        page.tick()
        page.wait(SIGN_IN)
        stub.forget()
        sign_in_again(person)
        page.quiet()
        # The sign-in itself, and the count of the band.
        assert sorted(stub.lines()) == ["GET api/requests?state=waiting&limit=1", "GET api/sources"]
