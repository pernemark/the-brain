"""The message after a source is switched on (M12-41): which sync starts now."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tests.console.fake import TOKEN_SETTINGS, FakeConsole, Row, run
from tests.console.operator import Operator
from tests.console.page import Page

NAME = '<img src=x onerror="window.ran=1">'
FIRST = " Its first sync starts shortly."
NEXT = " The next scheduled sync is in 12 minutes; one missed while it was off starts shortly."
NONE = ' It has no sync schedule: press "Sync now" to read it.'
# A schedule that gives no next time, as the server answers one that does not parse.
UNPARSED: dict[str, Any] = {"schedule": "not a schedule", "shown": {"next_sync_at": None}}

# what the source is, and what follows "<name> is on."
CASES: dict[str, tuple[dict[str, Any], str]] = {
    "no schedule": ({"schedule": None}, NONE),
    "no schedule, synced": ({"schedule": None, "runs": [run()]}, NONE),
    "no schedule at all": ({"schedule": None, "reconcile_schedule": None}, NONE),
    "schedule that does not parse": (UNPARSED, ""),
    "does not parse, synced": ({**UNPARSED, "runs": [run()]}, ""),
    "never synced": ({}, FIRST),
    "synced before": ({"runs": [run()]}, NEXT),
    "never succeeded": ({"runs": [run(status="failed", error="TimeoutError")]}, NEXT),
    # The answer holds the success, but not the newest run.
    "success only": ({"runs": [run()], "shown": {"last_sync": None}}, NEXT),
}


def add_off(fake: FakeConsole, case: str) -> tuple[Row, str]:
    values, rest = CASES[case]
    row = Row(NAME, settings=copy.deepcopy(TOKEN_SETTINGS), state="off", **copy.deepcopy(values))
    fake.rows = [row.approve()]
    return row, f"{NAME} is on.{rest}"


def told(page: Page, text: str) -> None:
    """A message with exactly this text, the markup of the name shown as text."""
    page.wait(
        "[...document.querySelectorAll('#toasts .toast-text')].some(e => e.textContent === $0)",
        text,
    )
    assert not page.exists("#toasts img, #main img")
    assert page.js("window.ran === undefined")


@pytest.mark.parametrize("case", list(CASES))
def test_from_the_switch_of_the_list(
    case: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    _, text = add_off(fake, case)
    operator.sources_again()
    operator.flip(NAME)
    told(page, text)


@pytest.mark.parametrize("case", list(CASES))
def test_from_the_switch_on_of_the_form(
    case: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row, text = add_off(fake, case)
    operator.edit(row)
    operator.press_main()
    page.wait_text("Test passed")
    assert operator.main_button() == "Switch on"
    operator.press_main()
    told(page, text)


def test_sync_now_can_be_pressed_after_the_switch(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    """Without a schedule the message points to "Sync now", which is there on the source's page."""
    row, text = add_off(fake, "no schedule")
    button = (
        "[...document.querySelectorAll('button')].find(e => e.textContent === 'Sync now').disabled"
    )
    operator.detail(row)
    assert page.js(button) is True
    page.click(None, ".switch")
    told(page, text)
    assert page.js(button) is False
    page.click("Sync now")
    page.wait_text("is queued.")
    assert operator.write_lines()[-1] == "POST api/sources/{id}/sync"
