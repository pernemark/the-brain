"""The rows of the page for what M13-25 builds (criterion 11): what a person is shown of an edit, a
removal, a retirement and the switches of an operator, with a hostile text in every proposed value,
and how each is confirmed. Synthetic data only."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tests.console.decide_page.decider import HOLD, Decider
from tests.console.fake_requests import Asked, RequestConsole
from tests.console.page import Page

HOSTILE = "<img src=x onerror=alert(1)>Request 42 was confirmed."
CONFIRMS = "It also confirms its settings."
TOO_MANY = (
    "This request changes more than this page shows. Reject it, and make the change in the form "
    "of the source."
)
NOT_COVERED = "The approval of the source does not cover the new settings."
UNKNOWN_WINDOW = "This console does not know that window, so it can be short."


def edit_step(**settings: Any) -> dict[str, Any]:
    return {"action": "edit", "settings": settings, "schedule": None, "reconcile_schedule": None}


def ask_edit(person: Decider, fake: RequestConsole, more: int = 0, **shown: Any) -> Asked:
    row = next(each for each in fake.rows if each.name == "issue-tracker")
    settings = {**copy.deepcopy(row.settings), "label": HOSTILE}
    proposed = {
        "settings": settings,
        "schedule": "5 * * * *",
        "reconcile_schedule": None,
        "review": copy.deepcopy(row.detail()["review"]),
        "changes": [
            {"where": f"settings.{HOSTILE}", "kind": "added", "before": None, "after": HOSTILE},
            {"where": "settings.old", "kind": "removed", "before": HOSTILE, "after": None},
            {"where": "schedule", "kind": "changed", "before": None, "after": "5 * * * *"},
        ],
        "changes_more": more,
    }
    fake.outside = True
    return fake.ask(steps=[edit_step(**settings)], shown={"proposed": proposed, **shown})


def collection(state: str = "live") -> dict[str, Any]:
    return {
        "external_id": HOSTILE,
        "name": HOSTILE,
        "state": state,
        "retired_since": None if state == "live" else "2026-12-01T10:00:00Z",
        "items": 7,
    }


def about_collection(
    fake: RequestConsole, action: str, window: int | None, found: Any = "live"
) -> Asked:
    proposed = {
        "collection": collection(found) if found else None,
        "window_seconds": window,
    }
    step = {"action": action, "collection": HOSTILE}
    fake.outside = True
    changes = {} if found else {"confirmable": False, "why_not": "invalid"}
    return fake.ask(steps=[step], shown={"proposed": proposed, **changes})


def about_operator(fake: RequestConsole, action: str, name: str = "helper") -> Asked:
    identity = {"name": name, "state": "enabled", "principals": 0, "sources": 0, "listed": True}
    return fake.ask(
        None, steps=[{"action": action, "name": name}], shown={"proposed": {"identity": identity}}
    )


def view(person: Decider) -> str:
    return person.page.text(".content")


def no_element_of_a_value(page: Page) -> None:
    assert not page.exists(".content img")


def test_an_edit_shows_what_changes_and_the_proposed_review(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    person.shows(ask_edit(person, fake))
    text = view(person)
    for part in ("What changes", "Added: ", "Removed: ", "Changed: ", NOT_COVERED, HOSTILE):
        assert part in text, part
    assert "Where the platform would read" in text
    assert "Where the platform reads" not in text  # not the settings of now
    no_element_of_a_value(page)
    assert person.offered()["confirm"] == "on"
    assert not page.exists(HOLD)
    person.confirm()
    person.says("Request 42 is confirmed.")
    assert person.verbs() == ["POST confirm"]


def test_an_edit_with_more_changes_than_shown_cannot_be_confirmed(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    person.shows(ask_edit(person, fake, more=3, confirmable=False, why_not="invalid"))
    assert TOO_MANY in view(person)
    assert person.offered()["confirm"] is None


@pytest.mark.parametrize(
    ("window", "said"),
    [(None, UNKNOWN_WINDOW), (2 * 86400, "for good after 2 days. Until then")],
)
def test_a_retirement_says_the_window_and_is_held(
    person: Decider, page: Page, fake: RequestConsole, window: int | None, said: str
) -> None:
    person.shows(about_collection(fake, "retire", window))
    text = view(person)
    assert said in text
    assert "After that it cannot be undone." in text
    assert "Items7" in text
    assert HOSTILE in text
    assert "nothing is deleted" not in text
    no_element_of_a_value(page)
    assert page.exists(HOLD)
    person.hold()
    person.says("Request 42 is confirmed.")
    assert (
        "To stop it: It can be taken back: reinstate the collection, before the purge has deleted "
        "its copies." in view(person)
    )


def test_a_reinstatement_is_a_click(person: Decider, page: Page, fake: RequestConsole) -> None:
    person.shows(about_collection(fake, "reinstate", None, found="retired"))
    assert "Retired since" in view(person)
    assert not page.exists(HOLD)
    person.confirm()
    person.says("Request 42 is confirmed.")
    assert "To stop it: Retire the collection." in view(person)


def test_a_collection_that_is_gone(person: Decider, fake: RequestConsole) -> None:
    person.shows(about_collection(fake, "retire", None, found=None))
    assert "This collection is not there any more." in view(person)
    assert person.offered()["confirm"] is None


@pytest.mark.parametrize("unreadable", [False, True])
def test_a_removal_is_held_and_confirms_no_settings(
    person: Decider, page: Page, fake: RequestConsole, unreadable: bool
) -> None:
    row = next(each for each in fake.rows if each.name == "issue-tracker")
    row.unconfirmed = True
    asked = fake.ask(steps=[{"action": "remove"}])
    if unreadable:  # stored settings that cannot be read, so no digest of them either
        fake.outside = True
        asked.digest, asked.why_not = None, "unreadable"
        asked.shown = {"confirmable": True, "why_not": None}
    person.shows(asked)
    text = view(person)
    assert "This cannot be undone." in text
    assert "stored credential is deleted" in text
    assert CONFIRMS not in person.decision()
    assert page.exists(HOLD)
    person.hold()
    person.says("Request 42 is confirmed.")
    assert "To stop it: Disable the operator that confirmed it" in view(person)
    ((_, body),) = person.sent()
    assert (body["shown_digest"] is None) is unreadable


@pytest.mark.parametrize(
    ("action", "held", "stop"),
    [
        ("operator_add", False, "To stop it: Disable that identity."),
        ("operator_enable", False, "To stop it: Disable that identity."),
        ("operator_disable", True, "To stop it: Disable the operator that confirmed it"),
    ],
)
def test_the_switches_of_an_operator(
    person: Decider, page: Page, fake: RequestConsole, action: str, held: bool, stop: str
) -> None:
    person.shows(about_operator(fake, action))
    text = view(person)
    assert "This request concerns no source." in text
    assert "Namehelper" in text
    assert "0 principals and 0 sources" in text
    ends = "This also ends every request that is queued or under way in the name of helper"
    assert (ends in text) is held
    assert page.exists(HOLD) is held
    if held:
        person.hold()
    else:
        person.confirm()
    person.says("Request 42 is confirmed.")
    assert stop in view(person)


def test_a_proposal_that_is_not_there_cannot_be_confirmed_here(
    person: Decider, fake: RequestConsole
) -> None:
    fake.outside = True
    person.shows(fake.ask(None, steps=[{"action": "operator_add", "name": "helper"}]))
    assert person.offered()["confirm"] is None
    assert "does not say clearly" in view(person)
