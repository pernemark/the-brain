"""What the page does not know (criterion 8): shown, marked, and the request is not understood.

``request_problems.js`` gives the paragraphs. The page offers no confirmation when there is one
(``decide_page/test_offer.py``).
"""

from __future__ import annotations

import json
from typing import Any

from tests.console.fake_requests import APPROVE, CREDENTIALS, ENABLE, TEST, RequestConsole, result
from tests.console.page import Page
from tests.console.request_page.reader import Reader
from tests.console.request_page.test_request import ask_draft
from tests.console.review_support import origin, reviewed

UNKNOWN = "This page does not know this "
SERVER = ". Use the page that came with the server."
CANNOT = "So this request cannot be confirmed here."
ODD = "odd‮<b>"
SHOWN = "odd\\u202e<b>"
PROBLEMS = """
(async () => { const { problemsIn } = await import('./static/request_problems.js');
  const { readRequest, task } = await import('./static/api.js');
  return problemsIn((await readRequest(task(), $0)).request).length; })()
"""


def marked(reader: Reader, page: Page, number: int = 42) -> str:
    """What stands above everything about a request that is not understood."""
    text = reader.request(number)
    assert page.exists(".request-above .not-understood.is-alarm")
    assert page.js("document.querySelector('.content > :first-child').matches('.request-above')")
    assert page.js(PROBLEMS, number) > 0
    # Each stands in a paragraph of its own.
    lines = "[...document.querySelectorAll('.content p')].map(e => e.textContent)"
    assert text.count(UNKNOWN) == sum(UNKNOWN in line for line in page.js(lines))
    return page.text(".not-understood")


STEPS: list[tuple[Any, str]] = [
    ({"action": ODD, "x": ODD}, f"action: {SHOWN}"),
    ({"action": "purge_all"}, "action: purge_all"),
    ({"x": 1}, 'action: {"x":1}'),
    (None, "action: null"),
    ({"action": "enable", ODD: ODD}, f"part of a step: {SHOWN}"),
    ({**TEST, "whole": True}, "part of a step: whole"),
    ({"action": "test", "sample": 5}, 'form of a step: {"action":"test","sample":5}'),
    ({**TEST, "sample": "5"}, 'form of a step: {"action":"test","sample":"5"'),
    ({"action": "approve", "references": []}, "form of a step: "),
    ({"action": "credentials", "fields": "token"}, "form of a step: "),
]


def check_step(step: Any, words: str, reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.outside = True
    # Beside a step that may stand there: another order is a problem of its own.
    first = isinstance(step, dict) and step.get("action") in ("approve", "credentials")
    fake.ask(steps=[step, TEST] if first else [APPROVE, step])
    text = marked(reader, page)
    assert text.startswith(f"{UNKNOWN}{words}")
    assert text.endswith(f"{SERVER}{CANNOT}")
    # It is among the steps too, whole, with everything that it holds.
    shown = page.texts("ol.steps > li")
    assert len(shown) == 2
    shown = shown[::-1] if first else shown
    if "part of a step" not in words:
        written = json.dumps(step, separators=(",", ":"), ensure_ascii=False).replace(ODD, SHOWN)
        assert shown[1].endswith(f"As it was asked: {written}")
    elif ODD in step:
        assert shown[1].endswith(f"part of a step: {SHOWN}: {SHOWN}{SERVER}")
    else:
        assert shown[1].endswith(f"part of a step: whole: true{SERVER}")


def test_a_step(reader: Reader, page: Page, fake: RequestConsole) -> None:
    for step, words in STEPS:
        fake.begin(step)
        check_step(step, words, reader, page, fake)


def test_no_step_at_all(reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.outside = True
    fake.ask(steps=[])
    assert marked(reader, page) == f"The request names nothing that it asks for.{CANNOT}"


UNCLEAR = "The server does not say clearly whether this can be confirmed."
VALUES: list[tuple[dict[str, Any], str]] = [
    ({"channel": ODD}, f"{UNKNOWN}way to ask: {SHOWN}{SERVER}"),
    (
        {"why_not": ODD, "confirmable": False},
        f"{UNKNOWN}reason why it cannot be confirmed: {SHOWN}{SERVER}",
    ),
    ({"confirmable": False}, UNCLEAR),
    ({"why_not": "changed"}, UNCLEAR),
    ({"asker_off": True}, UNCLEAR),
    ({"why_not": "asker_off", "confirmable": False}, UNCLEAR),
    ({"state": "running", "source_detail": None, "credentials": []}, UNCLEAR),
    ({"source": None, "source_detail": None, "credentials": []}, UNCLEAR),
    (
        {"proposed": {"changes_more": 1}},
        f'{UNKNOWN}change: {{"changes_more":1}}{SERVER}There are more changes than are shown.',
    ),
    (
        {"proposed": {"changes_more": None}},
        f'{UNKNOWN}change: {{"changes_more":null}}{SERVER}There are more changes than are shown.',
    ),
    (
        {"proposed": {"settings": {ODD: 1}, "changes_more": 0}},
        f'{UNKNOWN}change: {{"settings":{{"{SHOWN}":1}},"changes_more":0}}{SERVER}',
    ),
    (
        {"source_detail": None, "credentials": []},
        f"{UNCLEAR}The server gave no settings for a request that waits.",
    ),
    # Two digests while it can be confirmed: none is that of the settings the request is about.
    ({"settings_digest": "1" * 64}, UNCLEAR),
    ({"settings_digest": None}, UNCLEAR),
    ({"credentials": []}, "The server's answer about the credentials could not be read."),
]


def check_value(
    changes: dict[str, Any], words: str, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    asked = fake.ask()
    assert page.js(PROBLEMS, 42) == 0
    fake.outside = True
    asked.shown = changes
    assert marked(reader, page) == words + CANNOT * ("state" not in changes)
    asked.shown = {"proposed": None}
    assert page.js(PROBLEMS, 42) == 0
    reader.request(42)
    assert not page.exists(".request-above")


def test_a_value_of_a_request_that_waits(reader: Reader, page: Page, fake: RequestConsole) -> None:
    for changes, words in VALUES:
        fake.begin(changes)
        check_value(changes, words, reader, page, fake)


def test_a_state_a_code_and_an_outcome(reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.outside = True
    asked = fake.ask()
    asked.shown = {"state": ODD, "confirmable": False, "why_not": "state"}
    assert marked(reader, page) == f"{UNKNOWN}state: {SHOWN}{SERVER}"
    assert f"State{UNKNOWN}state: {SHOWN}{SERVER}" in page.text(".content")
    asked.shown = {}
    asked.moved("failed", failed_code=ODD)
    asked.result = result(("credentials", "done", None), ("approve", "failed", ODD),
                          ("test", ODD, None), ("enable", "not_started", None))  # fmt: skip
    assert marked(reader, page) == (
        f"{UNKNOWN}reason why it did not work: {SHOWN}{SERVER}{UNKNOWN}reason of a step: {SHOWN}"
        f"{SERVER}{UNKNOWN}outcome: {SHOWN}{SERVER}"
    )
    text = reader.section("State")
    assert text.startswith(f"It did not work.{UNKNOWN}reason why it did not work: {SHOWN}")
    assert f"{UNKNOWN}reason of a step: {SHOWN}" in text
    assert f"{UNKNOWN}outcome: {SHOWN}" in text


def test_a_credential(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """A ``settings_since``, a ``use`` and credentials that are left out."""
    asked = fake.ask()
    asked.since = {"console:token": ODD}
    fake.outside = True
    words = f"{UNKNOWN}approval of a credential: {SHOWN}{SERVER}"
    assert marked(reader, page) == words + CANNOT
    assert reader.section("Credentials") == f"Credential: console:tokenTo be entered.{words}"
    fake.row("issue-tracker").stored = {"console:token"}
    marked(reader, page)
    line = reader.section("Credentials")
    assert line.endswith(words)
    assert "Approved" not in line
    draft_, row = ask_draft(fake)
    use = {"name": "wiki_token", "use": ODD, "used_by": [], "more": 0}
    reviewed(row, credentials=[use], valid=False)
    assert marked(reader, page, draft_.number) == (
        f"{UNKNOWN}use of a credential: {SHOWN}{SERVER}{CANNOT}"
    )
    row.shown = {}
    reviewed(row, credentials_more=3, valid=False)
    text = marked(reader, page, draft_.number)
    assert text == f"There are more credentials than are shown.{CANNOT}"
    assert reader.section("Credentials").endswith("3 more credentials are not shown.")
    # One of a file that says it is the console's own, and the other way round.
    row.shown = {}
    reviewed(row, credentials=[{**use, "use": "own"}], valid=False)
    assert "about the credentials could not be read" in marked(reader, page, draft_.number)
    row.shown = {}
    reviewed(row, credentials=[{**use, "name": "other", "use": "first"}])
    assert "about the credentials could not be read" in marked(reader, page, draft_.number)


def test_names_of_the_steps_and_of_the_settings(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """What M13-30 must not let anybody confirm: a step about a credential that is not shown."""
    missing = "The request names a credential that the settings do not have: "
    unclear = "The server does not say clearly whether this credential is to be entered: "
    fields = {"action": "credentials", "fields": ["token", "key"]}
    fake.ask(steps=[fields])
    assert marked(reader, page) == f"{missing}key{CANNOT}"
    fake.ask(steps=[{**APPROVE, "references": ["console:token", "token"]}])
    assert marked(reader, page, 43) == f"{missing}token{CANNOT}"
    # The settings were changed since: no answer that cannot be read.
    fake.ask(digest="1" * 64, steps=[{**fields, "fields": ["key"]}, APPROVE])
    assert marked(reader, page, 44) == f"{missing}key{CANNOT}"
    # `asked` is not what the steps say, either way.
    fake.outside = True
    held = fake.ask()
    (one,) = held.detail()["credentials"]
    held.shown = {"credentials": [{**one, "asked": False}]}
    assert marked(reader, page, 45) == f"{unclear}console:token{CANNOT}"
    held.steps = [APPROVE]
    held.shown = {"credentials": [{**one, "asked": True}]}
    assert marked(reader, page, 45) == f"{unclear}console:token{CANNOT}"
    # With a step that is not known the server says `asked` for none.
    held.steps = [CREDENTIALS, {"action": "purge_all"}]
    held.shown = {"credentials": [{**one, "asked": False}]}
    assert marked(reader, page, 45) == f"{UNKNOWN}action: purge_all{SERVER}{CANNOT}"


ORDER = "The request names steps twice, or steps that do not go together in this order."


def test_the_order_of_the_steps(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """The contract has one order for the four that go together, each once."""
    fake.outside = True
    for number, steps in enumerate(
        ([APPROVE, CREDENTIALS], [TEST, TEST], [ENABLE, TEST], [CREDENTIALS, ENABLE, APPROVE]), 42
    ):
        fake.ask(steps=steps)
        assert marked(reader, page, number) == ORDER + CANNOT
    fake.outside = False
    for steps in ([CREDENTIALS, APPROVE, TEST, ENABLE], [CREDENTIALS, ENABLE], [TEST], [ENABLE]):
        assert page.js(PROBLEMS, fake.ask(steps=steps).number) == 0


def test_one_credential_twice(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """In the credentials, in the review, and in a step."""
    fake.outside = True
    unread = f"The server's answer about the credentials could not be read.{CANNOT}"
    held, row = fake.ask(), fake.row("issue-tracker")
    (one,) = held.detail()["credentials"]
    (own,) = row.review()["credentials"]
    other = {**own, "name": "console:other"}
    for credentials, uses in (
        ([one, {**one, "stored": True}], [own, own]),  # by the name
        ([one, {**one, "name": "console:other"}], [own, other]),  # by the field
        ([one], [own, {**own, "use": "own"}]),  # in the review alone
    ):
        held.shown = {"credentials": credentials}
        row.shown = {}
        reviewed(row, credentials=uses, valid=False)
        assert marked(reader, page) == unread
    row.shown = held.shown = {}
    assert page.js(PROBLEMS, 42) == 0
    placed, source = ask_draft(fake)  # a file of the deployment: it has a name and no field
    assert page.js(PROBLEMS, placed.number) == 0
    placed.shown = {"credentials": placed.detail()["credentials"] * 2}
    reviewed(source, credentials=source.review()["credentials"] * 2, valid=False)
    assert marked(reader, page, placed.number) == unread
    for step in ({**CREDENTIALS, "fields": ["token"] * 2},
                 {**APPROVE, "references": ["console:token"] * 2}):  # fmt: skip
        fake.ask(steps=[step])
        text = marked(reader, page, fake.asked[-1].number)
        assert text.startswith(f"{UNKNOWN}form of a step: ")


def test_what_a_credential_is_stored_under(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """An id or a name with which nothing could be sent."""
    fake.outside = True
    held, row = fake.ask(), fake.row("issue-tracker")
    row.id = "../../add"
    assert marked(reader, page) == f"{UNKNOWN}id of a source: ../../add{SERVER}{CANNOT}"
    row.id = "0b8f7c52-2f8e-4b0e-9a3d-5f1f7f0a1c42"
    held.steps = [{"action": "credentials", "fields": ["a/b"]}]
    row.settings["token_ref"] = "console:a/b"
    held.digest = row.digest
    assert marked(reader, page).startswith(f"{UNKNOWN}name of a credential: a/b{SERVER}")


def test_an_entry_of_the_review(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """The problems of the dialog of M13-31 count here as well."""
    fake.outside = True
    asked, row = ask_draft(fake, steps=[ENABLE])
    first = row.review()["addresses"][0]
    cases: list[tuple[dict[str, Any], str]] = [
        ({"access": [{"code": ODD, "where": None}]}, f"setting of who can see it: {SHOWN}"),
        ({"addresses": [{**first, "use": ODD}]}, f"use of an address: {SHOWN}"),
        ({"addresses": [{**first, "understood": False}]}, "An address cannot be read"),
        ({"addresses": [{**first, **origin(scheme="ftp")}]}, "kind of address: ftp"),
        ({"addresses": []}, "The server names no address that the platform would read from."),
        ({"more": 2}, "There are more addresses than are shown."),
        ({"more": None}, "The server's answer about these settings could not be read."),
        ({"access": None}, "The server's answer about these settings could not be read."),
    ]
    for changes, words in cases:
        row.shown = {}
        reviewed(row, **changes, valid=changes == {"addresses": []})
        assert words in marked(reader, page, asked.number), changes
    row.shown = {}
    row.settings = {**row.settings, "limit": 2**60}
    asked.digest = row.digest
    assert "a number that this page cannot show exactly" in marked(reader, page, asked.number)


def test_each_unknown_value_of_the_review(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """Not only the first of a kind, and the part itself says that something is missing."""
    fake.outside = True
    asked, row = ask_draft(fake)
    first = row.review()["addresses"][0]
    use = {"name": "wiki_token", "use": "use-one", "used_by": [], "more": 0}
    changes: dict[str, Any] = {
        "access": [{"code": code, "where": None} for code in ("code-one", "code-two", "code-one")],
        "addresses": [
            first,
            {**first, "use": "for-one"},
            {**first, "use": "for-two"},
            {**first, **origin(scheme="ftp")},
            {**first, **origin(scheme="gopher")},
        ],
        "credentials": [use, {**use, "name": "other", "use": "use-two"}],
    }
    reviewed(row, **changes, valid=False)
    asked.steps = [{"action": "approve", "references": ["wiki_token"]}, ENABLE]
    above = marked(reader, page, asked.number)
    for what, values in {
        "use of an address": ("for-one", "for-two"),
        "kind of address": ("ftp", "gopher"),
        "setting of who can see it": ("code-one", "code-two"),
        "use of a credential": ("use-one", "use-two"),
    }.items():
        for value in values:
            assert above.count(f"{UNKNOWN}{what}: {value}{SERVER}") == 1
    assert above.count("names no address") == 0
    how = "This page cannot say how it is used."
    who = "This page cannot say who it is."
    assert reader.section("Credentials").endswith(how)
    assert reader.section("Who can see it") == who
    shown = page.texts("ol.steps > li")
    assert shown[0].endswith(how)
    assert shown[1].endswith(who)
    # A review that cannot be read at all says nothing that may be half of it.
    row.shown = {}
    known = {**use, "use": "approved"}
    reviewed(row, credentials=[known], more=None, valid=False)
    above = marked(reader, page, asked.number)
    assert "The server's answer about these settings could not be read." in above
    assert reader.section("Credentials").endswith(how)
    assert "Approved for exactly" not in page.text(".content")


def test_a_credential_that_says_two_things(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """One of the console without a word whether it is stored, and a file that says it is."""
    fake.outside = True
    held = fake.ask(steps=[TEST])
    (one,) = held.detail()["credentials"]
    unread = "The server's answer about the credentials could not be read."
    held.shown = {"credentials": [{**one, "stored": None}]}
    assert marked(reader, page) == f"{unread}{CANNOT}"
    file, _ = ask_draft(fake, steps=[TEST])
    (one,) = file.detail()["credentials"]
    file.shown = {"credentials": [{**one, "stored": True, "stored_at": None}]}
    assert marked(reader, page, file.number) == f"{unread}{CANNOT}"


def test_a_source_that_was_removed(reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.outside = True
    held = fake.ask(steps=[TEST])
    fake.row("issue-tracker").state = "removed"
    assert "The source was removed." in reader.request(held)
    assert page.js(PROBLEMS, 42) == 0
    held.shown = {"confirmable": True, "why_not": None}
    assert marked(reader, page) == UNCLEAR + CANNOT


def test_a_state_of_the_source(reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.outside = True
    fake.ask(steps=[TEST])
    fake.row("issue-tracker").state = ODD
    assert marked(reader, page) == f"{UNKNOWN}state of a source: {SHOWN}{SERVER}{CANNOT}"
    assert f"State of the source{SHOWN}" in page.text(".content")


def test_a_source_without_a_usual_id_has_no_link(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    fake.outside = True
    asked = fake.ask(steps=[ENABLE]).moved("running")
    row = fake.row("issue-tracker")
    row.state = "on"
    for id_ in ("../../add", "x/edit", ""):
        row.id = id_
        text = " ".join(reader.request(asked).split())
        assert "To stop it: Switch the source off. Disable" in text
        assert not page.exists(".content a")
