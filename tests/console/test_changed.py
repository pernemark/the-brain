"""Switching on and testing only the settings the page has (``docs/work/M13-26.md`` criterion 5):
each view sends the digest of the answer it shows, and after ``changed`` it repeats nothing."""

from __future__ import annotations

import pytest

from tests.console.fake import FAILED, FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Answer, Stub
from tests.console.test_form import CHANGED as IN_FORM
from tests.console.test_form import elsewhere, press

ONE = "api/sources/{id}"
ENABLE, DISABLE, TEST = f"POST {ONE}/enable", f"POST {ONE}/disable", f"POST {ONE}/test"
TOLD = "The settings were changed since they were read."
VIEWS = pytest.mark.parametrize("view", ["list", "detail"])
SERVERS = pytest.mark.parametrize("checks", [True, False], ids=["checking", "not-checking"])


@pytest.fixture
def row(fake: FakeConsole) -> Row:
    """A source that is off and whose credential is approved."""
    return fake.row("eng-wiki").approve()


def shows(operator: Operator, view: str, row: Row) -> None:
    """The view, loaded now; the requests so far are forgotten."""
    if view == "list":
        operator.sources_again()
    else:
        operator.detail(row)
    operator.stub.forget()


def flip(operator: Operator, view: str, row: Row) -> None:
    if view == "list":
        operator.flip(row.name)
    else:
        operator.page.click(None, ".switch")


def switch(page: Page, view: str, row: Row) -> dict[str, object]:
    """The switch of the source, once it waits for nothing."""
    where = ".t-flip .switch" if view == "list" else ".switch"
    found = page.wait(
        "(() => { const input = document.querySelector($0);"
        " return input && input.getAttribute('aria-busy') !== 'true' ? { on: input.checked,"
        " state: input.parentElement.querySelector('.switch-state').textContent } : null; })()",
        where,
    )
    assert isinstance(found, dict)
    return found


def lines(operator: Operator) -> list[str]:
    """Every request since the view was shown, reads too."""
    found = operator.stub.lines()
    return [
        line.replace(row.id, "{id}")
        for line in found
        for row in operator.fake.rows
        if row.id in line
    ] + [line for line in found if line == "GET api/sources"]


def digests(operator: Operator) -> list[str]:
    return [request.json["expected_digest"] for request in operator.writes()]


# --- the digest that is sent ----------------------------------------------------------------------


@VIEWS
@SERVERS
def test_the_switch_sends_the_digest_that_its_view_shows(
    view: str, checks: bool, operator: Operator, page: Page, fake: FakeConsole, row: Row
) -> None:
    fake.checks_digest = checks
    shows(operator, view, row)
    first = row.digest
    elsewhere(row)
    flip(operator, view, row)
    page.wait_text(TOLD if checks else "eng-wiki is on.")
    page.quiet()
    assert operator.write_lines() == [ENABLE]
    assert digests(operator) == [first] != [row.digest]


@VIEWS
def test_after_a_refresh_the_switch_sends_the_new_digest(
    view: str, operator: Operator, page: Page, row: Row
) -> None:
    shows(operator, view, row)
    elsewhere(row)
    row.schedule = "*/7 * * * *"
    row.approve()
    page.tick()
    page.wait_text("every 7 min")
    flip(operator, view, row)
    page.wait_text("eng-wiki is on.")
    flip(operator, view, row)
    page.wait_text("eng-wiki is off.")
    assert operator.write_lines() == [ENABLE, DISABLE]
    on, off = operator.said()
    assert on == {"expected_digest": row.digest, "unconfirmed_shown": False}
    assert off == {}


@SERVERS
def test_the_test_of_the_detail_sends_the_digest_shown(
    checks: bool, operator: Operator, page: Page, fake: FakeConsole, row: Row
) -> None:
    fake.checks_digest = checks
    shows(operator, "detail", row)
    first = row.digest
    elsewhere(row)
    page.click("Test connection")
    page.wait_text(TOLD if checks else "Test passed")
    page.quiet()
    assert operator.write_lines() == [TEST]
    assert digests(operator) == [first] != [row.digest]


@pytest.mark.parametrize("step", [TEST, ENABLE, "anyway"])
@SERVERS
def test_the_form_sends_its_own_digest(
    step: str, checks: bool, operator: Operator, page: Page, fake: FakeConsole, row: Row
) -> None:
    fake.checks_digest = checks
    fake.report = FAILED if step == "anyway" else fake.report
    operator.edit(row)
    first = row.digest
    if step != TEST:
        press(operator)
        page.wait_text("Test failed" if step == "anyway" else "Test passed")
    elsewhere(row)
    operator.stub.forget()
    if step == "anyway":
        page.click("Switch on anyway")
    else:
        operator.press_main()
    page.wait_text(IN_FORM if checks else "Test passed" if step == TEST else "eng-wiki is on.")
    page.quiet()
    assert operator.write_lines() == [TEST if step == TEST else ENABLE]
    assert digests(operator) == [first] != [row.digest]


# --- after `changed` ------------------------------------------------------------------------------


@VIEWS
def test_after_changed_the_switch_is_back_and_the_source_is_read_once(
    view: str, operator: Operator, page: Page, row: Row
) -> None:
    shows(operator, view, row)
    elsewhere(row)
    row.schedule = "*/7 * * * *"
    row.approve()
    flip(operator, view, row)
    page.wait_text(TOLD)
    page.wait_text("every 7 min")  # the source was read again, and shows
    page.quiet()
    assert switch(page, view, row) == {"on": False, "state": "Off"}
    assert row.state == "off"
    assert operator.toasts() == [TOLD]
    assert lines(operator) == [ENABLE, f"GET {ONE}"]
    # Only a second click of the person sends the new digest.
    flip(operator, view, row)
    page.wait_text("eng-wiki is on.")
    assert operator.write_lines() == [ENABLE, ENABLE]
    assert digests(operator)[1] == row.digest


def test_after_changed_the_detail_reads_the_source_once_and_tests_nothing(
    operator: Operator, page: Page, row: Row
) -> None:
    shows(operator, "detail", row)
    elsewhere(row)
    row.schedule = "*/7 * * * *"
    row.approve()
    page.click("Test connection")
    page.wait_text(TOLD)
    page.wait_text("every 7 min")
    page.quiet()
    operator.idle()
    assert page.text(".report") == ""
    assert operator.toasts() == [TOLD]
    assert lines(operator) == [TEST, f"GET {ONE}"]
    page.click("Test connection")
    page.wait_text("Test passed")
    assert digests(operator)[1] == row.digest


@pytest.mark.parametrize("step", [TEST, ENABLE])
def test_after_changed_the_form_offers_the_current_settings(
    step: str, operator: Operator, page: Page, row: Row
) -> None:
    operator.edit(row)
    if step == ENABLE:
        press(operator)
        page.wait_text("Test passed")
    elsewhere(row)
    operator.stub.forget()
    press(operator)
    page.wait_text(IN_FORM)
    page.quiet()
    assert lines(operator) == [step]  # nothing is read before the person asks for it
    assert row.state == "off"
    assert "wiki.example.org" in page.value("Settings")
    assert operator.main_button() == "Save and approve credential"
    press(operator)
    assert lines(operator) == [step]
    page.click("Load the current settings")
    page.wait(
        "[...document.querySelectorAll('textarea')].some(e => "
        "e.value.includes('other.example.org'))"
    )
    operator.idle()
    assert lines(operator) == [step, f"GET {ONE}"]
    assert operator.main_button() == "Test connection"
    press(operator)
    page.wait_text("Test passed")
    assert digests(operator)[1] == row.digest


@pytest.mark.parametrize("action", ["list", "detail", "test"])
@pytest.mark.parametrize("answer", [Answer(503, {}), Answer(drop=True)], ids=["503", "lost"])
def test_a_reading_that_does_not_work_has_no_message_of_its_own(
    action: str, answer: Answer, operator: Operator, page: Page, stub: Stub, row: Row
) -> None:
    view = "list" if action == "list" else "detail"
    shows(operator, view, row)
    elsewhere(row)
    gate = stub.hold("GET", f"api/sources/{row.id}", answer)
    if action == "test":
        page.click("Test connection")
    else:
        flip(operator, view, row)
    page.wait_text(TOLD)
    gate.wait_arrived()
    gate.release()
    page.quiet()
    assert operator.toasts() == [TOLD]
    assert len(operator.writes()) == 1
    assert row.state == "off"


@VIEWS
def test_a_reading_that_an_action_overtook_is_not_shown(
    view: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole, row: Row
) -> None:
    """The person switches on again while the source is read: the older answer changes nothing."""
    shows(operator, view, row)
    elsewhere(row)
    old = Answer(200, {"now": fake.now, "credential_entry": True, "source": row.detail()})
    gate = stub.hold("GET", f"api/sources/{row.id}", old)
    flip(operator, view, row)
    page.wait_text(TOLD)
    gate.wait_arrived()
    fake.checks_digest = False
    flip(operator, view, row)
    page.wait_text("eng-wiki is on.")
    gate.release()
    page.quiet()
    assert switch(page, view, row) == {"on": True, "state": "On"}


def test_a_source_removed_meanwhile_shows_as_removed(
    operator: Operator, page: Page, row: Row, fake: FakeConsole
) -> None:
    shows(operator, "detail", row)
    elsewhere(row)
    gate = operator.stub.hold("GET", f"api/sources/{row.id}")
    page.click(None, ".switch")
    page.wait_text(TOLD)
    gate.wait_arrived()
    row.state, row.removed_at = "removed", fake.now
    gate.release()
    page.wait("document.querySelector('.badge.is-removed')")
    assert not page.exists(".switch")


def test_a_reading_of_a_view_that_was_left_changes_no_other_view(
    operator: Operator, page: Page, row: Row, fake: FakeConsole
) -> None:
    shows(operator, "detail", row)
    elsewhere(row)
    gate = operator.stub.hold("GET", f"api/sources/{row.id}")
    page.click(None, ".switch")
    page.wait_text(TOLD)
    gate.wait_arrived()
    operator.detail(fake.row("team-share"))
    gate.release()
    page.quiet()
    assert page.text("#band h1") == "team-share"
