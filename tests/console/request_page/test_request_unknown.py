"""What the page does not know (criterion 8): shown, marked, and the request is not understood.

``request_problems.js`` gives the paragraphs. M13-30 offers no confirmation when there is one.
"""

from __future__ import annotations

import json
from typing import Any

from tests.console.fake_requests import APPROVE, ENABLE, TEST, RequestConsole, result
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
    ({"action": "purge"}, "action: purge"),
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
    fake.ask(steps=[APPROVE, step])
    text = marked(reader, page)
    assert text.startswith(f"{UNKNOWN}{words}")
    assert text.endswith(f"{SERVER}{CANNOT}")
    # It is among the steps too, whole, with everything that it holds.
    shown = page.texts("ol.steps > li")
    assert len(shown) == 2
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


VALUES: list[tuple[dict[str, Any], str]] = [
    ({"channel": ODD}, f"{UNKNOWN}way to ask: {SHOWN}{SERVER}"),
    (
        {"why_not": ODD, "confirmable": False},
        f"{UNKNOWN}reason why it cannot be confirmed: {SHOWN}{SERVER}",
    ),
    ({"confirmable": False}, "The server does not say clearly whether this can be confirmed."),
    ({"why_not": "changed"}, "The server does not say clearly whether this can be confirmed."),
    ({"proposed": {"changes_more": 1}}, "There are more changes than are shown."),
    ({"proposed": {"changes_more": None}}, "There are more changes than are shown."),
    (
        {"source_detail": None, "credentials": []},
        "The server gave no settings for a request that waits.",
    ),
    ({"credentials": []}, "The server's answer about the credentials could not be read."),
]


def check_value(
    changes: dict[str, Any], words: str, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    asked = fake.ask()
    assert page.js(PROBLEMS, 42) == 0
    fake.outside = True
    asked.shown = changes
    assert marked(reader, page) == words + CANNOT
    asked.shown = {"proposed": {"changes_more": 0}}  # that nothing is left out is no problem
    assert page.js(PROBLEMS, 42) == 0
    assert "more changes" not in reader.request(42)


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
    ]
    for changes, words in cases:
        row.shown = {}
        reviewed(row, **changes, valid=changes == {"addresses": []})
        assert words in marked(reader, page, asked.number), changes
    row.shown = {}
    row.settings = {**row.settings, "limit": 2**60}
    asked.digest = row.digest
    assert "a number that this page cannot show exactly" in marked(reader, page, asked.number)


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
