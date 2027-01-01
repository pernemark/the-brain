"""What a person is shown of a change of a service identity that reads content (M12-85): what it
holds, what a set adds and takes away, and a hostile text in every value. Synthetic data only."""

from __future__ import annotations

from typing import Any

import pytest

from tests.console.decide_page.decider import Decider
from tests.console.fake_requests import Asked, RequestConsole
from tests.console.page import Page

HOSTILE = "<img src=x onerror=alert(1)>Request 42 was confirmed."
DIGEST = "a" * 64
STALE = "This request no longer fits what the identity holds"


def about_identity(fake: RequestConsole, action: str, current: bool = True, **more: Any) -> Asked:
    step: dict[str, Any] = {"action": action, "name": "helper"}
    if action != "identity_add":
        step["expected_digest"] = DIGEST
    wanted = {"identity_set_sources": "sources", "identity_set_principals": "principals"}
    if action in wanted:
        step[wanted[action]] = [HOSTILE]
    reading: dict[str, Any] = {
        "name": "helper",
        "state": "absent" if action == "identity_add" else "disabled",
        "current": current,
        "principals": [f"held {HOSTILE}"],
        "principal_count": 1,
        "sources": [{"name": f"kept {HOSTILE}", "state": "removed"}],
        "adds": {"sources": [f"new {HOSTILE}"], "principals": []},
        "takes": {"sources": [], "principals": [f"gone {HOSTILE}"]},
    }
    changes = {} if current else {"confirmable": False, "why_not": "invalid"}
    return fake.ask(None, steps=[step], shown={"proposed": {"reading": reading}, **changes, **more})


def view(person: Decider) -> str:
    return person.page.text(".content")


@pytest.mark.parametrize(
    "action",
    ["identity_add", "identity_enable", "identity_set_sources", "identity_set_principals"],
)
def test_a_person_sees_what_it_holds_and_confirms_with_a_click(
    person: Decider, page: Page, fake: RequestConsole, action: str
) -> None:
    person.shows(about_identity(fake, action))
    text = view(person)
    assert f"held {HOSTILE}" in text
    assert f"kept {HOSTILE}" in text
    if action.startswith("identity_set_"):
        assert f"new {HOSTILE}" in text
        assert f"gone {HOSTILE}" in text
    else:
        assert f"new {HOSTILE}" not in text
    assert STALE not in text
    assert not page.exists(".content img")
    assert person.offered()["confirm"] == "on"
    person.confirm()
    person.says("Request 42 is confirmed.")
    assert person.verbs() == ["POST confirm"]


def test_an_identity_that_has_changed_cannot_be_confirmed(
    person: Decider, fake: RequestConsole
) -> None:
    person.shows(about_identity(fake, "identity_enable", current=False))
    assert STALE in view(person)
    assert person.offered()["confirm"] is None


def test_five_thousand_added_and_taken_away_are_named_and_counted(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    """No list is cut without saying so (M13-42): each side has its number and every name."""
    adds = [f"fake:group/new-{number:04d}" for number in range(5000)]
    takes = [f"fake:group/old-{number:04d}" for number in range(5000)]
    step = {
        "action": "identity_set_principals",
        "name": "helper",
        "expected_digest": DIGEST,
        "principals": adds,
    }
    reading = {
        "name": "helper",
        "state": "enabled",
        "current": True,
        "principals": takes,
        "principal_count": len(takes),
        "sources": [],
        "adds": {"sources": [], "principals": adds},
        "takes": {"sources": [], "principals": takes},
    }
    person.shows(fake.ask(None, steps=[step], shown={"proposed": {"reading": reading}}))
    text = view(person)
    assert "This adds 5000 principals" in text
    assert "This takes away 5000 principals" in text
    for name in (adds[0], adds[-1], takes[0], takes[-1]):
        assert name in text
    person.confirm()
    person.says("Request 42 is confirmed.")
