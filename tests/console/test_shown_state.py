"""The state of a source that the page shows and sends (``docs/work/M13-40.md`` criterion 4,
decisions 3 and 4): the form follows the answers to its own requests and nothing else, and the
switch sends what it shows. The same against the real process is in
``tests/worker/test_console_shown_state.py``."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.console.fake import FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_support import catch_holds, draft, go_on, let_it_go, opened
from tests.console.stub import Stub
from tests.console.test_form import APPROVE, CHANGED, CREATE, KEY, ONE, TOKEN, UPDATE, fill, press

ENABLE, DISABLE = f"POST {ONE}/enable", f"POST {ONE}/disable"
TEST = f"POST {ONE}/test"
TWO: dict[str, Any] = {
    "base_url": "https://wiki.example.org",
    "token_ref": "console:token",
    "private_key_ref": "console:private_key",
}
UNAPPROVED = (
    "Stored, not approved for these settings. If you do not know for which address it was entered, "
    "enter it again."
)
STORED = "Enter a value to replace it."


def sent(stub: Stub) -> list[str]:
    """The state in each write that has one."""
    bodies = [request.json for request in stub.writes() if request.body]
    return [body["shown_state"] for body in bodies if "shown_state" in body]


# --- the form -------------------------------------------------------------------------------------


def test_the_form_sends_the_state_of_its_last_answer(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """Added, two credentials, approved, tested, switched on, then edited and approved again: each
    request has the state that the one before it answered."""
    fill(operator, TWO, access_token="s3cret", credential_1_of_2="k3y")
    for told in ("approved.", "Test passed", "new-one is on."):
        press(operator)
        page.wait_text(told)
        operator.idle()
    page.fill("Sync schedule", "*/20 * * * *")
    page.fill("Access token", "another")
    press(operator)
    page.wait("document.querySelector('#main .actions .primary').textContent === 'Test connection'")
    lines = [CREATE, KEY, TOKEN, APPROVE, TEST, ENABLE, UPDATE, TOKEN, APPROVE]
    assert operator.write_lines() == lines
    assert sent(stub) == fake.states  # the fake refuses any other one too
    assert len(fake.states) == len(lines) - 2  # but the addition and the test
    assert len(set(fake.states)) == len(fake.states)  # each act leaves another one


def test_what_somebody_else_did_is_found_and_the_form_loads_it(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("eng-wiki")
    operator.edit(row)
    digest = row.digest
    row.away_and_back()
    assert row.digest == digest
    catch_holds(page)
    press(operator)
    let_it_go(page)
    page.wait_text(CHANGED)
    assert operator.write_lines() == [APPROVE]
    assert operator.toasts() == [CHANGED]
    press(operator)
    assert operator.write_lines() == [APPROVE]
    page.click("Load the current settings")
    page.wait("!document.querySelector('[aria-busy=true]')")
    operator.settled()
    assert UNAPPROVED in page.visible_text()
    page.fill("Access token", "again")
    press(operator)
    page.wait_text("approved.")
    assert sent(stub)[1:] == fake.states[1:]


@pytest.mark.parametrize("step", ["enable", "credential", "edit"])
def test_every_other_request_of_an_old_form_is_refused_too(
    step: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = fake.row("eng-wiki").approve()
    operator.edit(row)
    if step == "enable":
        press(operator)
        page.wait_text("Test passed")
    elif step == "credential":
        page.fill("Access token", "typed")
    else:
        page.fill("Sync schedule", "3 3 * * *")
    row.away_and_back()
    row.state = "on"
    press(operator)
    page.wait_text(CHANGED)
    lines = {"enable": ENABLE, "credential": TOKEN, "edit": UPDATE}
    assert operator.write_lines()[-1] == lines[step]
    assert row.approved is None


def test_the_words_beside_a_stored_credential_follow_the_last_answer(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    """They are about the saved settings, not about text that is being typed."""
    row = fake.row("eng-wiki").approve()
    operator.edit(row)
    assert STORED in page.visible_text()
    page.fill("Settings", json.dumps({**row.settings, "base_url": "https://other.example.org"}))
    assert UNAPPROVED not in page.visible_text()
    row.approved = None
    operator.sources()
    operator.edit(row)
    assert UNAPPROVED in page.visible_text()
    assert STORED not in page.visible_text()
    catch_holds(page)
    press(operator)
    let_it_go(page)
    page.wait_text("approved.")
    assert STORED in page.visible_text()
    assert UNAPPROVED not in page.visible_text()


# --- the switch -----------------------------------------------------------------------------------

VIEWS = pytest.mark.parametrize("view", ["list", "detail"])


def shows(operator: Operator, view: str, row: Row) -> None:
    operator.sources_again()
    if view == "detail":
        operator.detail(row)


def flip(operator: Operator, view: str, row: Row) -> None:
    if view == "list":
        operator.flip(row.name)
    else:
        operator.page.click(None, ".switch")


@VIEWS
def test_the_switch_sends_the_state_that_it_shows(
    view: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("eng-wiki").approve()
    shows(operator, view, row)
    for _ in range(2):  # on, off and on again on the same card
        for state in ("on", "off"):
            flip(operator, view, row)
            page.quiet()
            operator.idle()
            assert row.state == state
    assert operator.write_lines() == [ENABLE, DISABLE, ENABLE, DISABLE]
    assert sent(stub) == fake.states
    row.away_and_back(stored=False)
    flip(operator, view, row)
    page.wait_text("The settings were changed since they were read.")
    assert row.state == "off"
    page.quiet()  # it reads the source again, and the next click has what that showed
    operator.idle()
    flip(operator, view, row)
    page.quiet()  # the words of an earlier switch can still be there
    operator.idle()
    page.wait_text("eng-wiki is on.")
    assert sent(stub)[-1] == fake.states[-1] != fake.states[-3]


@VIEWS
def test_for_a_draft_the_state_is_that_of_the_settings_in_the_dialog(
    view: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """The list reads the source on the click: what it showed before is not what was confirmed."""
    row = draft(fake)
    shows(operator, view, row)
    if view == "list":
        row.version += 1
    state = row.source_state
    flip(operator, view, row)
    opened(page)
    go_on(page)
    page.wait_text("client-draft is on.")
    assert sent(stub) == [state]
