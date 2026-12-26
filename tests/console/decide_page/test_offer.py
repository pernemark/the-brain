"""What is offered and what stands in its place (criterion 2), and what is sent (criterion 3): the
pure functions of ``request_offer.js``, and the page beside them."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from tests.console.decide_page.decider import (
    CHANGED,
    FIELDS,
    LINE,
    MISSING,
    UNSENT,
    Decider,
    steps,
    two,
)
from tests.console.fake import FakeConsole
from tests.console.fake_requests import APPROVE, ENABLE, SET_UP, Asked, RequestConsole
from tests.console.page import Page
from tests.console.request_page.test_request_unknown import STEPS, VALUES
from tests.console.review_support import origin, reviewed, user
from tests.console.stub import Stub, refusal

OFFER = "(await import('./static/request_offer.js')).offerOf($0, $1)"
CONFIRMS = "(await import('./static/request_offer.js')).confirmBody($0)"
STORES = "(await import('./static/request_offer.js')).storeBody($0, $1, $2)"
KNOWN = {"outdated": False, "refused": False, "entryOff": False, "typed": False, "waits": False}
NOT_KNOWN = "This page does not know all of this request, so it cannot be confirmed here."
NOBODY = "This token is valid but its identity is not an enabled operator."
NO_ENTRY = (
    "This server cannot store or read credentials now. Open this request again to try once more."
)
AGAIN = (
    "Open this request again to try once more. If it stays so, ask whoever runs this deployment."
)
NO_ENTRY_STORE = (
    f"This server cannot store credentials now. The value may have been stored. {AGAIN}"
)
NO_ENTRY_CONFIRM = (
    f"This server cannot read its stored credentials now. Nothing was confirmed. {AGAIN}"
)
WHY = {
    "asker_off": "The client that asked for this is switched off. This request cannot be confirmed "
    "while it is.",
    "removed": "The source was removed. This request cannot be confirmed.",
    "unreadable": "The source's settings cannot be read, so they cannot be shown. This request "
    "cannot be confirmed.",
    "changed": "The source has other settings now than those the client asked for. You see the "
    "ones of now. This request cannot be confirmed.",
    "invalid": "What was asked for is not there any more, or cannot be done from here. This "
    "request cannot be confirmed.",
    "not_counted": "Nobody has counted in the last 24 hours what this would remove. Ask for a "
    "count first.",
}


def offered(**changes: Any) -> dict[str, Any]:
    """All of it offered, but for ``changes``."""
    everything = {"reject": True, "fields": True, "confirm": True, "on": True, "clear": True}
    return {**everything, "why": None, **changes}


def refused(why: str, **changes: Any) -> dict[str, Any]:
    """The request as it stands cannot be confirmed."""
    return offered(fields=False, confirm=False, clear=False, why=why, **changes)


NONE = refused("", reject=False, on=False) | {"why": None}


def ready(fake: RequestConsole, **more: Any) -> Asked:
    """A request with everything that a confirmation by a click needs."""
    asked = fake.ask(**{"since": {"console:token": "same"}, **more})
    fake.row("issue-tracker").stored = {"console:token"}
    return asked


def reason(asked: Asked, why: str, fake: RequestConsole) -> None:
    """The request cannot be confirmed any more, for this reason."""
    row = fake.row("issue-tracker")
    if why == "asker_off":
        asked.asker_off = True
    elif why == "removed":
        row.state, row.removed_at = "removed", "2026-12-22T14:30:00Z"
    elif why == "changed":
        row.schedule = "9 * * * *"
    else:
        asked.why_not = why


def test_each_condition_alone(person: Decider, page: Page, fake: RequestConsole) -> None:
    """The table of decision 1, from the answers of the stub."""
    asked = ready(fake)
    whole = asked.detail()

    def gives(request: dict[str, Any], **known: bool) -> Any:
        return page.js(OFFER, request, {**KNOWN, **known})

    assert gives(whole) == offered()
    # What this view knows.
    changed = offered(fields=False, confirm=False, why=CHANGED)
    assert gives(whole, outdated=True) == changed
    assert gives(whole, refused=True) == {**NONE, "why": NOBODY}
    assert gives(whole, entryOff=True) == refused(NO_ENTRY)
    assert gives(whole, typed=True) == offered(confirm=False, why=UNSENT)
    assert gives(whole, waits=True) == offered(on=False)
    # The credentials.
    row = fake.row("issue-tracker")
    row.stored = set()
    missing = offered(confirm=False, why=MISSING)
    assert gives(asked.detail()) == missing
    assert gives(asked.detail(), typed=True)["why"] == UNSENT
    assert gives(asked.detail(), outdated=True) == changed
    # One that is not asked for hinders nothing here: the server says whether it does.
    fake.begin("not asked")
    assert gives(fake.ask(steps=[ENABLE]).detail()) == offered(fields=False)
    assert gives(fake.ask(steps=[ENABLE]).detail(), entryOff=True) == offered(fields=False)
    # The state: nothing in any other one.
    for state in (
        "queued",
        "running",
        "done",
        "failed",
        "rejected",
        "withdrawn",
        "expired",
        "lost",
    ):
        assert gives({**whole, "state": state}) == NONE, state
        assert gives({**whole, "state": state}, refused=True) == NONE, state
    # `confirmable`, by each reason that the server gives, before everything that the view knows.
    for why, words in WHY.items():
        fake.begin(why)
        asked = ready(fake)
        reason(asked, why, fake)
        request = asked.detail()
        assert request["why_not"] == why
        for known in ({}, {"outdated": True}, {"typed": True}):
            assert gives(request, **known) == refused(words), why
    # The first that holds is said: a stored credential changes nothing at the server's reason.
    odd = {**whole, "confirmable": False, "why_not": None}
    assert gives(odd) == refused("This request cannot be confirmed.")


def reviews(fake: RequestConsole) -> dict[str, dict[str, Any]]:
    """Reviews with something that is not understood, or that are not whole."""
    row = fake.row("issue-tracker")
    whole = copy.deepcopy(row.review())
    use = whole["credentials"][0]
    return {
        "a use": {**whole, "credentials": [{**use, "use": "odd"}]},
        "an address": {**whole, "addresses": [{**origin(), "use": "write"}]},
        "more": {**whole, "more": 1},
        "credentials_more": {**whole, "credentials_more": 1},
        "none": {},
    }


def test_nothing_that_is_not_understood(person: Decider, page: Page, fake: RequestConsole) -> None:
    """Each unknown of M13-19's decision 7, in a request that the server would confirm."""

    def gives(request: dict[str, Any]) -> Any:
        return page.js(OFFER, request, KNOWN)

    for step, _ in STEPS:
        fake.begin(step)
        first = isinstance(step, dict) and step.get("action") in ("approve", "credentials")
        request = ready(fake, steps=SET_UP[:2]).detail()
        request["steps"] = [step, ENABLE] if first else [APPROVE, step]
        assert gives(request) == refused(NOT_KNOWN), step
    assert gives({**request, "steps": []}) == refused(NOT_KNOWN)
    for changes, _ in VALUES:
        fake.begin(changes)
        request = ready(fake).detail() | changes
        # What cannot be confirmed anyway says that in place of it, and what is over nothing.
        answer = gives(request)
        assert answer["confirm"] is answer["fields"] is answer["clear"] is False, changes
        if request["state"] == "waiting":
            assert answer["reject"] is True
        if request["confirmable"] and request["state"] == "waiting":
            assert answer == refused(NOT_KNOWN), changes
    row = fake.row("issue-tracker")
    for case, review in reviews(fake).items():
        request = ready(fake).detail()
        request["source_detail"] = {**request["source_detail"], "review": review}
        assert gives(request) == refused(NOT_KNOWN), case
    assert gives(ready(fake).detail()) == offered()
    assert row.shown == {}


def test_the_bodies(person: Decider, page: Page, fake: RequestConsole) -> None:
    """The digest is that of the settings on the screen, and never the request's own; the state is
    the one in which the request shows its source, also without its settings."""
    row = fake.row("issue-tracker")
    asked = fake.ask(digest="1" * 64)
    request = asked.detail()
    assert request["settings_digest"] != request["source_detail"]["settings_digest"] == row.digest
    assert page.js(CONFIRMS, request) == {
        "shown_digest": row.digest,
        "shown_state": row.source_state,
        "asked_at": asked.asked_at,
    }
    assert page.js(CONFIRMS, {**request, "source_detail": None}) == {
        "shown_digest": None,
        "shown_state": row.source_state,
        "asked_at": asked.asked_at,
    }
    assert page.js(STORES, request, "a\n", "3" * 64) == {
        "expected_digest": row.digest,
        "shown_state": "3" * 64,  # that of the answer to the value before
        "unconfirmed_shown": True,
        "value": "a\n",
    }


# --- in the page ----------------------------------------------------------------------------------


def _why(why: str) -> Callable[[Decider, Asked, RequestConsole], None]:
    def prepare(person: Decider, asked: Asked, fake: RequestConsole) -> None:
        reason(asked, why, fake)
        person.shows(asked)

    return prepare


def _unknown(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    fake.outside = True
    asked.shown = {"steps": [APPROVE, {"action": "levitate"}]}
    person.shows(asked)


def _digests(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    fake.outside = True
    asked.shown = {"settings_digest": "1" * 64}
    person.shows(asked)


def _outdated(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    person.shows(asked)
    fake.row("issue-tracker").schedule = "9 * * * *"
    person.refresh()
    person.pass_()


def _typed(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    person.shows(asked)
    person.type("x")
    person.pass_()


def _missing(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    fake.row("issue-tracker").stored = set()
    person.shows(asked)


def _entry_off(person: Decider, asked: Asked, fake: RequestConsole) -> None:
    person.shows(asked)
    fake.entry = False
    person.type("x")
    person.store()
    person.says(NO_ENTRY_STORE)
    person.pass_()


IN_THE_PAGE: dict[str, tuple[Callable[[Decider, Asked, RequestConsole], None], str]] = {
    **{why: (_why(why), words) for why, words in WHY.items()},
    "not known": (_unknown, NOT_KNOWN),
    "two digests": (_digests, NOT_KNOWN),
    "outdated": (_outdated, CHANGED),
    "typed": (_typed, UNSENT),
    "missing": (_missing, MISSING),
    "no entry": (_entry_off, NO_ENTRY),
}


@pytest.mark.parametrize("group", range(3))
def test_the_sentence_in_the_page_and_reject_with_each(
    group: int, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    for case in list(IN_THE_PAGE)[group::3]:
        prepare, words = IN_THE_PAGE[case]
        fake.begin(case)
        fake.entry = True
        asked = ready(fake)
        prepare(person, asked, fake)
        found = person.offered()
        assert found["why"] == words
        assert (found["reject"], found["confirm"]) == ("on", None)
        assert (found["fields"] is None) is (case not in ("typed", "missing"))
        clear = case in ("typed", "missing", "outdated")
        assert ("carried out in your name" in person.decision()) is clear
        stub.forget()
        person.reject()
        person.says("Request 42 is rejected." + (" " if case == "typed" else "")
                    + ("What you typed was cleared." if case == "typed" else ""))  # fmt: skip
        assert person.sent() == [("POST reject", {})]
        assert asked.state == "rejected"
        text = person.section("State")
        assert "Rejected by operator." in text
        assert "A credential that was entered for it stays stored" in text
        assert person.offered() == {"reject": None, "confirm": None, "fields": None, "why": None}


def test_a_request_with_no_credential_to_enter_has_no_fields(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    """Also when no credential may be entered in the browser: a file is not entered there."""
    fake.entry = False
    row = fake.row("issue-tracker")
    row.settings = {**two(), "token_ref": "one", "key_ref": "two"}
    reviewed(row, credentials=[
        {"name": name, "use": "known", "used_by": [user()], "more": 0} for name in ("one", "two")
    ])  # fmt: skip
    person.shows(fake.ask(steps=[{**APPROVE, "references": ["one", "two"]}, ENABLE]))
    assert person.offered() == {"reject": "on", "confirm": "on", "fields": None, "why": None}
    assert not page.exists(FIELDS)


@pytest.mark.parametrize("act", ["confirm", "reject", "store"])
def test_a_refusal_of_the_identity_takes_everything_away(
    act: str, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    asked = ready(fake)
    person.shows(asked)
    stub.once("PUT" if act == "store" else "POST", ".*",
              refusal(403, "forbidden", "The server's words."))  # fmt: skip
    if act == "store":
        person.type("s3cret")
        person.store()
        person.says(f"{NOBODY} This value was not stored.")
    else:
        {"confirm": person.confirm, "reject": person.reject}[act]()
        person.says(NOBODY)
    assert page.js("document.activeElement === document.querySelector($0)", LINE)
    person.pass_()
    nothing = {"reject": None, "confirm": None, "fields": None, "why": NOBODY}
    assert person.offered() == nothing
    person.refresh()
    assert person.offered() == nothing
    person.shows(asked)  # until the view is opened anew
    assert person.offered()["confirm"] == "on"


def test_the_fake_has_credentials_of_the_console() -> None:
    """What the tests above rest on."""
    assert FakeConsole().row("issue-tracker").settings["token_ref"] == "console:token"


def test_two_credentials_one_of_them_stored(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    """Each that is asked for counts."""
    row = fake.row("issue-tracker")
    row.settings = two()
    asked = fake.ask(steps=steps("key", "token"))
    for stored, why in (({"console:key"}, MISSING), ({"console:token"}, MISSING),
                        ({"console:key", "console:token"}, None)):  # fmt: skip
        row.stored = set(stored)
        person.shows(asked)
        assert person.offered()["why"] == why
        assert len(page.texts(FIELDS)) == 2
