"""The question before a stored credential goes to another address (``docs/work/M13-41.md``
criteria 6 and 7, decision 5), in Chrome against the stub. The time of a hold is ended by the test.
All names, hosts and addresses are synthetic."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

from tests.console.fake import FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_support import (
    FORM_HOLD,
    HOLD,
    catch_holds,
    draft,
    end_hold,
    gone,
    let_it_go,
    opened,
)
from tests.console.stub import Answer, Request, Stub
from tests.console.test_form import APPROVE, CREATE, KEY, ONE, TOKEN, UPDATE, WIKI, fill, press
from tests.console.test_look import low_contrast
from tests.console.test_shown_state import UNAPPROVED

Json = dict[str, Any]
CHECK, TEST, ENABLE = "POST api/sources/check", f"POST {ONE}/test", f"POST {ONE}/enable"
HELD = ("button", "Hold to save and approve")
STORED_AT = "22 December 2026, 14:35 UTC"
END = " Hold the button to go on, or enter it again."
SMB: Json = {
    "backend": "smb",
    "host": "files.example.org",
    "share": "team",
    "username_ref": "console:username",
    "password_ref": "console:password",
    "principal_host": "files.example.org",
    "base_url": "https://files.example.org/",
}
WEB: Json = {
    "seeds": [{"url": "https://docs.example.org/"}],
    "include": [{"host": "docs.example.org"}],
    "token_ref": "console:token",
}


def held(
    fake: FakeConsole, settings: Json, kind: str = "confluence", *, approved: bool = True
) -> Row:
    """A source whose credentials are stored, and approved for its settings or not."""
    row = Row("held-one", kind, copy.deepcopy(settings), "off").approve()
    if not approved:
        row.approved = None
    fake.rows.append(row)
    return row


def write(page: Page, settings: Any) -> None:
    page.fill("Settings", json.dumps(settings))


def quiet(operator: Operator) -> None:
    """Nothing that writes was sent, and nothing is on its way."""
    operator.page.quiet()
    operator.idle()
    assert [line for line in operator.write_lines() if line != CHECK] == []


# --- another address ------------------------------------------------------------------------------


OTHER_ADDRESSES: dict[str, tuple[str, Json, Json]] = {
    # The type, the settings before, and what is another one in them.
    "another host": ("confluence", WIKI, {"base_url": "https://other.example.org"}),
    "another scheme": ("confluence", WIKI, {"base_url": "http://wiki.example.org"}),
    "another port": ("confluence", WIKI, {"base_url": "https://wiki.example.org:8443"}),
    "another path": ("confluence", WIKI, {"base_url": "https://wiki.example.org/second"}),
    "the default port": ("confluence", WIKI, {"base_url": "https://wiki.example.org:443"}),
    "capital letters": ("confluence", WIKI, {"base_url": "https://WIKI.example.org"}),
    "a dot at the end": ("confluence", WIKI, {"base_url": "https://wiki.example.org."}),
    "one that is not understood": ("confluence", WIKI, {"base_url": "wiki"}),
    "another port of a share": ("files", SMB, {"port": 1445}),
    "another share": ("files", SMB, {"share": "archive"}),
    "a directory of the share": ("files", SMB, {"share_path": "in"}),
    "all subdomains": (
        "web",
        WEB,
        {"include": [{"host": "docs.example.org", "subdomains": True}]},
    ),
    "one more": (
        "web",
        WEB,
        {"include": [{"host": "docs.example.org"}, {"host": "b.example.org"}]},
    ),
    "one less": ("web", WEB, {"include": []}),
}


@pytest.mark.parametrize("case", OTHER_ADDRESSES)
def test_a_stored_credential_does_not_follow_by_a_click(
    case: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    """Mutations: no question; the origin alone, or ``written`` alone, is compared."""
    kind, before, changes = OTHER_ADDRESSES[case]
    row = held(fake, before, kind)
    operator.edit(row)
    operator.stub.forget()
    catch_holds(page)
    write(page, {**before, **changes})
    press(operator)
    assert operator.write_lines() == [CHECK]
    quiet(operator)
    said = let_it_go(page)
    assert STORED_AT in said
    assert " may have been entered for another address. Hold the button to go on, or enter " in said
    page.wait_text("approved.")
    assert operator.write_lines() == [CHECK, UPDATE, APPROVE]  # and it asks the server once
    assert row.settings == {**before, **changes}


def test_what_the_sentence_says(operator: Operator, page: Page, fake: FakeConsole) -> None:
    row = held(fake, WIKI)
    operator.edit(row)
    catch_holds(page)
    write(page, {**WIKI, "base_url": "https://other.example.org/one"})
    press(operator)
    assert let_it_go(page) == (
        f"The credential that was stored on {STORED_AT} goes to https://other.example.org:443 "
        "(https://other.example.org/one) now. It may have been entered for another address." + END
    )


def test_two_credentials_and_many_addresses(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    hosts = [{"host": f"h{place}.example.org"} for place in range(5)]
    row = held(fake, {**WEB, "key_ref": "console:key"}, "web")
    row.store("console:key")
    operator.edit(row)
    catch_holds(page)
    write(page, {**row.settings, "seeds": [{"url": "https://a.example.org/"}], "include": hosts})
    press(operator)
    said = let_it_go(page)
    assert said.startswith(
        f"The credentials that were stored on {STORED_AT} and 22 December 2026, 14:38 UTC go to "
        "https://a.example.org:443 (https://a.example.org/), and to "
    )
    assert "and to 3 more now. They may have been entered for another address." in said
    assert said.endswith("or enter them again.")


# --- a review that does not say all ---------------------------------------------------------------


def _changed(change: Callable[[Json], None]) -> Callable[[FakeConsole], Any]:
    def scripted(fake: FakeConsole) -> Any:
        def answer(request: Request) -> Answer:
            found = fake(request)
            found.body["review"] = copy.deepcopy(found.body["review"])
            change(found.body["review"])
            return found

        return answer

    return scripted


NOT_ALL: dict[str, Callable[[Json], None]] = {
    "more than are shown": lambda review: review.update(more=1),
    "one that is not understood": lambda review: review["addresses"][0].update(
        understood=False, scheme=None, host=None, port=None
    ),
    "one that is cut": lambda review: review["addresses"][0].update(written_cut=True),
    "a use that is not known": lambda review: review["addresses"][0].update(use="mirror"),
    "none at all": lambda review: review.update(addresses=[]),
    "no review": lambda review: review.clear(),
}


@pytest.mark.parametrize("case", NOT_ALL)
def test_addresses_that_nobody_can_compare_are_other_ones(
    case: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """The settings differ in a space alone."""
    row = held(fake, WIKI)
    operator.edit(row)
    catch_holds(page)
    stub.once("POST", ".*/check", _changed(NOT_ALL[case])(fake))
    write(page, {**WIKI, "spaces": [{"key": "OPS"}]})
    press(operator)
    quiet(operator)
    let_it_go(page)
    page.wait_text("approved.")


@pytest.mark.parametrize("cut", [True, False])
def test_two_long_addresses_are_the_same_only_when_they_are_whole(
    cut: bool, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    long = "https://wiki.example.org/" + "a" * (3000 if cut else 1000)
    row = held(fake, {**WIKI, "base_url": long})
    operator.edit(row)
    write(page, {**row.settings, "spaces": [{"key": "OPS"}]})
    press(operator)
    assert page.exists(FORM_HOLD) is cut
    assert (operator.write_lines()[-1] == CHECK) is cut


def test_a_type_that_the_page_does_not_know(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    """A page that is older than its server."""
    row = held(fake, {"place": "a", "token_ref": "console:token"}, "gopher")
    operator.edit(row)
    write(page, {**row.settings, "page": 2})
    press(operator)
    quiet(operator)
    assert page.exists(FORM_HOLD)


# --- a credential that is not approved ------------------------------------------------------------


def test_a_form_that_is_filled_with_one_that_is_not_approved_asks(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = held(fake, WIKI, approved=False)
    operator.edit(row)
    operator.stub.forget()
    assert f"{UNAPPROVED} It was stored on {STORED_AT}." in page.visible_text()
    catch_holds(page)
    press(operator)
    quiet(operator)
    let_it_go(page)
    page.wait_text("approved.")
    assert operator.write_lines() == [APPROVE]
    # From here on the form knows it.
    operator.idle()
    write(page, {**WIKI, "spaces": [{"key": "OPS"}]})
    press(operator)
    assert operator.write_lines() == [APPROVE, CHECK, UPDATE, APPROVE]


def test_one_that_is_missing_leaves_the_other_one_unknown(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = held(fake, {**WIKI, "private_key_ref": "console:private_key"}, approved=False)
    row.stored.remove("console:private_key")
    operator.edit(row)
    page.fill("Credential 1 of 2", "k3y")
    press(operator)
    quiet(operator)
    assert page.exists(FORM_HOLD)


# --- it is let go, or not held --------------------------------------------------------------------


@pytest.fixture
def asked(operator: Operator, page: Page, fake: FakeConsole) -> Row:
    """The form with another address, whose button has to be held."""
    row = held(fake, WIKI)
    operator.edit(row)
    operator.stub.forget()
    catch_holds(page)
    write(page, {**WIKI, "base_url": "https://other.example.org"})
    press(operator)
    page.wait("document.querySelector($0)", FORM_HOLD)
    return row


def test_a_hold_that_is_let_go_too_early(asked: Row, operator: Operator, page: Page) -> None:
    page.click(None, FORM_HOLD)
    assert end_hold(page) == 0
    page.focus(FORM_HOLD)
    for key in ("Enter", " "):
        page.key(key)
        assert end_hold(page) == 0
    quiet(operator)
    assert page.exists(FORM_HOLD)
    assert not page.exists("dialog")


@pytest.mark.parametrize("key", ["Enter", " "])
def test_a_key_that_is_held(asked: Row, key: str, operator: Operator, page: Page) -> None:
    page.focus(FORM_HOLD)
    page.key(key, up=False)
    page.wait("window.holds.size === 1")
    quiet(operator)
    assert end_hold(page) == 1
    page.key(key, down=False)
    page.wait_text("approved.")
    assert asked.credential_state(True) == "ready"


@pytest.mark.parametrize("how", ["Cancel", "Escape", "Go on"])
def test_a_click_that_no_hold_can_precede(
    asked: Row, how: str, operator: Operator, page: Page
) -> None:
    page.js("document.querySelector($0).click()", FORM_HOLD)
    page.wait("document.querySelector('dialog')?.open")
    said = page.text("dialog")
    assert "It may have been entered for another address. Do you want to go on?" in said
    assert page.js("document.activeElement.textContent") == "Cancel"
    if how == "Escape":
        page.key("Escape")
    else:
        page.click(how, "dialog button")
    gone(page)
    if how == "Go on":
        page.wait_text("approved.")
        assert operator.write_lines() == [CHECK, UPDATE, APPROVE]
    else:
        quiet(operator)
        assert page.exists(FORM_HOLD)


def test_each_change_of_the_form_takes_the_button_back(
    asked: Row, operator: Operator, page: Page
) -> None:
    page.fill("Sync schedule", "3 3 * * *")
    assert not page.exists(FORM_HOLD)
    assert operator.main_button() == "Save and approve credential"
    press(operator)  # it is asked anew, for what is in the form now
    assert page.exists(FORM_HOLD)
    page.fill("Access token", "entered again")
    assert not page.exists(FORM_HOLD)
    press(operator)
    page.wait_text("approved.")
    assert operator.write_lines() == [CHECK, CHECK, UPDATE, TOKEN, APPROVE]


def test_what_a_reader_of_the_screen_has(asked: Row, page: Page) -> None:
    (node,) = [n for n in page.tree() if (n["role"], n["name"]) == HELD]
    assert STORED_AT in node["description"]
    assert page.js("document.activeElement === document.querySelector($0)", FORM_HOLD)
    for dark in (False, True):
        page.media(dark=dark)
        assert low_contrast(page) == []


def test_the_state_is_compared_after_the_hold_too(
    asked: Row, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """The second operator enters a value while the first one reads the sentence."""
    asked.store("console:token")
    let_it_go(page)
    page.wait_text("This source has changed since this form was filled")
    assert operator.write_lines() == [CHECK, UPDATE]
    assert asked.settings == WIKI
    page.click("Load the current settings")
    page.wait_text("Stored on 22 December 2026, 14:38 UTC. Enter a value to replace it.")


# --- no question ----------------------------------------------------------------------------------


def test_another_space_or_schedule_is_one_click(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    """Mutation: each edit is asked about."""
    row = held(fake, WIKI)
    operator.edit(row)
    operator.stub.forget()
    page.fill("Sync schedule", "3 3 * * *")
    press(operator)
    page.wait_text("approved.")
    assert operator.write_lines() == [UPDATE, APPROVE]  # nothing to compare
    operator.idle()
    write(page, {**WIKI, "spaces": [{"key": "OPS"}]})
    press(operator)
    assert operator.write_lines() == [UPDATE, APPROVE, CHECK, UPDATE, APPROVE]


def test_a_change_and_back_in_the_form(operator: Operator, page: Page, fake: FakeConsole) -> None:
    row = held(fake, WIKI)
    operator.edit(row)
    operator.stub.forget()
    write(page, {**WIKI, "base_url": "https://other.example.org"})
    press(operator)
    assert page.exists(FORM_HOLD)
    write(page, WIKI)
    page.fill("Sync schedule", "3 3 * * *")
    press(operator)
    page.wait_text("approved.")
    assert operator.write_lines() == [CHECK, UPDATE, APPROVE]


def test_two_changes_one_after_the_other(operator: Operator, page: Page, fake: FakeConsole) -> None:
    """Each saved one is another address, and so is the way back."""
    row = held(fake, WIKI)
    operator.edit(row)
    operator.stub.forget()
    for place in ("https://b.example.org", "https://c.example.org", WIKI["base_url"]):
        catch_holds(page)
        write(page, {**WIKI, "base_url": place})
        press(operator)
        assert place in let_it_go(page)
        page.wait(
            "document.querySelector('#main .actions .primary').textContent === $0",
            "Test connection",
        )
        operator.idle()
    assert operator.write_lines() == [CHECK, UPDATE, APPROVE] * 3


def test_a_value_that_this_form_stored_is_known(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """The approval fails: pressed again, only the approval is sent."""
    two = {**WIKI, "private_key_ref": "console:private_key"}
    fill(operator, two, access_token="s3cret", credential_1_of_2="k3y")
    stub.once("POST", ".*/approve", Answer(503, {}))
    press(operator)
    assert operator.write_lines() == [CREATE, KEY, TOKEN, APPROVE]
    press(operator)
    page.wait_text("approved.")
    assert operator.write_lines() == [CREATE, KEY, TOKEN, APPROVE, APPROVE]


def test_a_new_address_with_its_credential(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = held(fake, WIKI)
    operator.edit(row)
    operator.stub.forget()
    write(page, {**WIKI, "base_url": "https://other.example.org"})
    page.fill("Access token", "for the other one")
    press(operator)
    page.wait_text("approved.")
    assert operator.write_lines() == [UPDATE, TOKEN, APPROVE]


# --- the dialog of settings that nobody has confirmed ---------------------------------------------


def test_a_clients_draft_has_one_dialog_and_one_hold(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = draft(fake, WIKI)
    row.approved = None
    operator.edit(row)
    operator.stub.forget()
    catch_holds(page)
    operator.press_main()
    text = opened(page)
    assert (
        f"The credential that was stored on {STORED_AT} goes to https://wiki.example.org:443"
        in text
    )
    assert "Hold the button to go on." in text
    page.click(None, HOLD)
    page.quiet()
    assert operator.write_lines() == [CHECK]
    page.mouse("mousePressed", *page.point(HOLD))
    page.wait("window.holds.size === 1")
    assert end_hold(page) == 1
    gone(page)
    page.wait_text("approved.")
    assert operator.write_lines() == [CHECK, APPROVE]
    assert not page.exists(FORM_HOLD)
