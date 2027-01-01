"""A set-up from its request to its end (criterion 1)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.console.decide_page.decider import MISSING, Decider, steps, two
from tests.console.fake_requests import ENABLE, RequestConsole
from tests.console.page import Page
from tests.console.stub import Stub

JUST_NOW = "Stored just now, for these settings."
LOSSLESS = "first line\n  second: \u00e4\u4e16\U0001f600\u00a0 \n\n"


@pytest.mark.parametrize("fields", [(), ("token",), ("key", "token")])
def test_from_the_request_to_the_source_that_is_on(
    fields: tuple[str, ...], person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    row = fake.row("issue-tracker")
    row.unconfirmed = True
    row.settings = {
        0: {"base_url": "https://issues.example.org"},
        1: row.settings,
        2: two(),
    }[len(fields)]
    wanted = steps(*fields) if fields else steps()[1:]
    asked = fake.ask(steps=wanted)
    person.catch_timers()
    person.shows(asked)
    count = len(fields)
    assert page.texts(".request-fields label") == [
        f"Credential {place + 1} of {count}" for place in range(count)
    ]
    body: dict[str, Any] = {"expected_digest": row.digest, "unconfirmed_shown": True}
    first = row.source_state
    if fields:
        assert person.offered() == {"reject": "on", "confirm": None, "fields": "on", "why": MISSING}
        for place in range(count):
            person.type(f"{LOSSLESS}{place}\n", place + 1, count)
        person.store()
        person.says(
            {1: "The credential is stored.", 2: "Credentials 1 and 2 of 2 are stored."}[count]
        )
        assert person.typed() == [""] * count
        assert page.texts(".request-fields .hint").count(JUST_NOW) == count
        assert person.sent() == [
            (
                f"PUT credentials/{field}",
                {**body, "shown_state": state, "value": f"{LOSSLESS}{place}\n"},
            )
            for place, (field, state) in enumerate(zip(fields, fake.states, strict=True))
        ]
        # Each has the state that the answer to the one before gave.
        assert len({first, *fake.states, row.source_state}) == count + 1
        person.pass_()
    else:
        assert not page.exists(".request-fields")
    assert person.offered() == {
        "reject": "on", "confirm": "on", "fields": "on" if fields else None, "why": None
    }  # fmt: skip
    assert row.state == "draft"
    state = row.source_state
    stub.forget()
    person.confirm()
    person.says("Request 42 is confirmed.")
    assert person.sent() == [
        (
            "POST confirm",
            {"shown_digest": row.digest, "shown_state": state, "asked_at": asked.asked_at},
        )
    ]
    text = person.section("State")
    assert "Confirmed by operator. It is carried out next." in text
    assert "To stop it: " in text
    assert person.offered() == {"reject": None, "confirm": None, "fields": None, "why": None}
    asked.moved("running")
    person.five_seconds()
    page.wait_text("It is being carried out since")
    assert "To stop it: " in person.section("State")
    fake.carry_out(asked)
    person.five_seconds()
    page.wait_text("Done.")
    text = person.section("State")
    assert "To stop it: " not in text
    assert text.count(": done.") == len(wanted)
    assert row.state == "on"
    assert person.verbs() == ["POST confirm"]


def test_without_a_schedule_no_first_sync_is_promised_after_the_confirmation(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    row = fake.row("issue-tracker")
    row.schedule = row.reconcile_schedule = None
    asked = fake.ask(steps=[ENABLE])
    person.shows(asked)
    assert "It has no sync schedule" in page.text("ol.steps")
    person.confirm()
    person.says(f"Request {asked.number} is confirmed.")
    text = page.text(".content")
    assert "With a sync schedule it is read by that schedule; without one" in text
    assert "starts shortly" not in text
