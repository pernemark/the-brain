"""The form of a source whose settings nobody has confirmed: the dialog comes before its first
request that writes, whatever was changed in it (``docs/work/M13-28.md`` decision 5)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.console.fake import FAILED, FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_support import (
    CANNOT,
    DIALOG,
    buttons,
    confirming,
    draft,
    go_on,
    gone,
    opened,
)
from tests.console.stub import Answer, Stub, refusal
from tests.console.test_form import WIKI, fill, press

ONE = "api/sources/{id}"
CHECK, UPDATE = "POST api/sources/check", f"PUT {ONE}"
TOKEN, APPROVE = f"PUT {ONE}/credentials/token", f"POST {ONE}/approve"
TEST, ENABLE = f"POST {ONE}/test", f"POST {ONE}/enable"
CRON = "*/20 * * * *"
CHANGES: dict[str, dict[str, Any]] = {
    "nothing": {},
    "schedule": {"schedule": CRON},
    "harmless": {"settings": {**WIKI, "spaces": [{"key": "OPS"}]}},
}


@pytest.fixture
def row(fake: FakeConsole) -> Row:
    """A draft that names a credential which is entered in the console; none is stored."""
    found = draft(fake, WIKI)
    found.approved, found.stored = None, set()
    return found


def change(page: Page, case: str) -> dict[str, Any]:
    """Change the form, and give what it says then."""
    changes = CHANGES[case]
    if "schedule" in changes:
        page.fill("Sync schedule", CRON)
    if "settings" in changes:
        page.fill("Settings", json.dumps(changes["settings"]))
    crons = {"schedule": "0 * * * *", "reconcile_schedule": "0 2 * * *"}
    return {**crons, "settings": WIKI, **changes}


def elsewhere(row: Row) -> None:
    row.settings = {**row.settings, "base_url": "https://elsewhere.example.org"}


@pytest.mark.parametrize("case", CHANGES)
def test_one_click_does_not_store_a_credential_for_an_address_nobody_was_shown(
    case: str, operator: Operator, page: Page, row: Row
) -> None:
    operator.edit(row)
    page.fill("Credential 1 of 1", "s3cret")
    values = change(page, case)
    operator.stub.forget()
    first = row.digest
    operator.press_main()
    text = opened(page)
    page.quiet()
    assert operator.write_lines() == [CHECK]
    name = {"name": "client-draft", "connector_type": "confluence"}
    assert operator.writes()[0].json == {**name, **values}
    assert "https://wiki.example.org:443" in text
    assert "s3cret" not in text
    assert values["settings"]["spaces"][0]["key"] in page.text(".settings-text")
    assert (CRON in text) is (case == "schedule")
    assert buttons(page) == ["Confirm and save, and approve the credential", "Cancel"]
    assert row.unconfirmed

    page.click("Cancel", "button")
    gone(page)
    page.quiet()
    operator.idle()
    assert operator.write_lines() == [CHECK]
    assert page.value("Credential 1 of 1") == "s3cret"
    assert page.js("document.activeElement === document.querySelector('#main .actions .primary')")

    operator.press_main()
    opened(page)
    go_on(page)
    page.wait_text("client-draft is saved and its credential is approved.")
    updated = [] if case == "nothing" else [UPDATE]
    assert operator.write_lines() == [CHECK, CHECK, *updated, TOKEN, APPROVE]
    sent = [each.json for each in operator.writes()[2:]]
    if updated:
        assert sent.pop(0) == {**confirming(first), **values}
    assert sent == [
        {**confirming(row.digest), "value": "s3cret"},
        {**confirming(row.digest), "references": ["console:token"]},
    ]
    assert not row.unconfirmed

    # Confirmed once: the next steps ask no more, also after another change.
    for step in ("Test passed", "client-draft is on."):
        operator.idle()
        operator.press_main()
        page.wait_text(step)
    page.fill("Reconcile schedule", "1 1 * * *")
    press(operator)
    assert operator.write_lines()[-4:] == [TEST, ENABLE, UPDATE, APPROVE]
    assert not page.exists("dialog")


@pytest.mark.parametrize("step", ["test", "anyway"])
def test_a_draft_that_needs_no_credential_is_shown_before_its_test(
    step: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    fake.report = FAILED if step == "anyway" else fake.report
    row = draft(fake, {"seeds": [{"url": "https://docs.example.org/"}]}, connector_type="web")
    operator.edit(row)
    operator.stub.forget()
    assert operator.main_button() == "Test connection"
    operator.press_main()
    assert "https://docs.example.org:443" in opened(page)
    assert buttons(page) == ["Confirm and test", "Cancel"]
    page.quiet()
    assert operator.write_lines() == [CHECK]
    go_on(page)
    page.wait_text("Test failed" if step == "anyway" else "Test passed")
    assert operator.writes()[-1].json == confirming(row.digest)
    operator.idle()
    if step == "anyway":
        page.click("Switch on anyway")
    else:
        operator.press_main()
    page.wait_text("client-draft is on.")
    assert operator.write_lines() == [CHECK, TEST, ENABLE]
    assert operator.writes()[-1].json == confirming(row.digest)


def test_after_loading_the_current_settings_it_comes_again(
    operator: Operator, page: Page, row: Row
) -> None:
    operator.edit(row)
    page.fill("Credential 1 of 1", "s3cret")
    first = row.digest
    operator.press_main()
    opened(page)
    elsewhere(row)
    go_on(page)
    page.wait_text("The settings were changed since they were read.")
    page.quiet()
    assert operator.write_lines() == [CHECK, TOKEN]
    assert operator.writes()[-1].json == {**confirming(first), "value": "s3cret"}
    assert row.unconfirmed
    assert row.stored == set()
    operator.stub.forget()
    page.click("Load the current settings")
    page.wait("document.querySelector('.code').value.includes('elsewhere.example.org')")
    operator.idle()
    page.fill("Credential 1 of 1", "s3cret")
    operator.press_main()
    assert "https://elsewhere.example.org:443" in opened(page)
    page.quiet()
    assert operator.write_lines() == [CHECK]
    go_on(page)
    page.wait_text("is approved.")
    assert operator.writes()[-1].json["expected_digest"] == row.digest


def test_it_comes_again_also_when_the_settings_loaded_are_the_ones_it_showed(
    operator: Operator, page: Page, row: Row
) -> None:
    operator.edit(row)
    page.fill("Credential 1 of 1", "s3cret")
    before = row.settings
    operator.press_main()
    opened(page)
    elsewhere(row)
    go_on(page)
    page.wait_text("The settings were changed since they were read.")
    row.settings = before
    page.click("Load the current settings")
    page.wait("[...document.querySelectorAll('label')].some(e => e.control?.value === '')")
    operator.idle()
    page.quiet()
    page.fill("Credential 1 of 1", "s3cret")
    operator.stub.forget()
    operator.press_main()
    opened(page)
    page.quiet()
    assert operator.write_lines() == [CHECK]


def test_it_depends_on_the_form_and_not_on_the_mark(
    operator: Operator, page: Page, row: Row
) -> None:
    """Somebody else has confirmed the source since: this person has still seen nothing."""
    operator.edit(row)
    page.fill("Credential 1 of 1", "s3cret")
    row.unconfirmed = False
    operator.press_main()
    assert "https://wiki.example.org:443" in opened(page)
    page.quiet()
    assert operator.write_lines() == [CHECK]


def test_after_a_failure_it_comes_again_only_for_other_settings(
    operator: Operator, page: Page, stub: Stub, row: Row
) -> None:
    operator.edit(row)
    page.fill("Credential 1 of 1", "s3cret")
    page.fill("Sync schedule", CRON)
    stub.once("PUT", "api/sources/[^/]+", Answer(503, {}))
    operator.press_main()
    opened(page)
    go_on(page)
    page.wait("document.querySelector('.toast.is-failure')")
    operator.idle()
    stub.once("PUT", "api/sources/[^/]+", Answer(503, {}))
    press(operator)  # the same settings: the person has seen them
    assert not page.exists("dialog")
    assert operator.write_lines() == [CHECK, UPDATE, UPDATE]
    assert {each.json["unconfirmed_shown"] for each in operator.writes()[1:]} == {True}
    page.fill("Sync schedule", "*/30 * * * *")
    operator.press_main()
    assert "*/30 * * * *" in opened(page)
    page.quiet()
    assert operator.write_lines() == [CHECK, UPDATE, UPDATE, CHECK]
    go_on(page)
    page.wait_text("is approved.")
    assert not row.unconfirmed


@pytest.mark.parametrize("end", ["\n", "\r", "\r\n", " "], ids=["lf", "cr", "crlf", "blank"])
def test_the_form_asks_about_its_own_source_and_not_one_with_a_similar_name(
    end: str, operator: Operator, page: Page, fake: FakeConsole, row: Row
) -> None:
    """A field of one line drops the line break of the name."""
    draft(fake).name = "team-wiki"
    row.name = f"team-wiki{end}"
    operator.edit(row)
    page.fill("Credential 1 of 1", "s3cret")
    operator.press_main()
    opened(page)
    assert operator.writes()[-1].json["name"] == row.name
    shown = "team-wiki" + "".join(f"\\u{ord(each):04x}" for each in end)
    assert shown in page.texts(f"{DIALOG} .client-text")
    assert "team-wiki" not in page.texts(f"{DIALOG} .client-text")


@pytest.mark.parametrize("cron", [" 0 * * * *", "0 * * * *\n", "0  *\t* * * "])
def test_a_schedule_that_was_not_touched_stays_as_it_is(
    cron: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = draft(fake, {"seeds": [{"url": "https://docs.example.org/"}]}, connector_type="web")
    row.schedule = row.reconcile_schedule = cron
    operator.edit(row)
    operator.press_main()
    opened(page)
    assert operator.writes()[-1].json["schedule"] == cron
    assert operator.writes()[-1].json["reconcile_schedule"] == cron
    go_on(page)
    page.wait_text("Test passed")
    assert operator.write_lines() == [CHECK, TEST]
    assert operator.writes()[-1].json == confirming(row.digest)


def test_a_save_that_sends_nothing_confirms_nothing(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = draft(fake)
    operator.edit(row)
    page.fill("Sync schedule", CRON)
    page.fill("Sync schedule", row.schedule or "")
    assert operator.main_button() == "Save and approve credential"
    press(operator)
    assert not page.exists("dialog")
    assert operator.writes() == []
    assert row.unconfirmed
    assert operator.main_button() == "Test connection"
    operator.press_main()
    opened(page)
    assert operator.write_lines() == [CHECK]


def test_the_end_of_the_session_ends_the_dialog_of_the_form(
    operator: Operator, page: Page, stub: Stub, row: Row
) -> None:
    """A request of the view before learns it; the form keeps its text."""
    operator.sources_again()
    gate = stub.hold("POST", "api/sources/.*/disable", Answer(401, {}))
    operator.flip("docs-site")
    gate.wait_arrived()
    operator.edit(row)
    page.fill("Credential 1 of 1", "s3cret")
    page.fill("Sync schedule", CRON)
    operator.stub.forget()
    operator.press_main()
    opened(page)
    gate.release()
    page.wait("document.querySelector('.sign-in-dialog')?.open")
    page.quiet()
    assert not page.exists(DIALOG)
    assert operator.write_lines() == [CHECK]
    assert (page.value("Sync schedule"), page.value("Credential 1 of 1")) == (CRON, "")


def test_settings_that_the_server_refuses_are_shown_at_their_field(
    operator: Operator, page: Page, stub: Stub, row: Row
) -> None:
    operator.edit(row)
    page.fill("Credential 1 of 1", "s3cret")
    operator.stub.forget()
    stub.once("POST", "api/sources/check", refusal(422, "invalid", "Not this.", "settings"))
    press(operator)
    page.wait_text("Not this.")
    assert not page.exists("dialog")
    assert operator.write_lines() == [CHECK]
    assert page.js("document.activeElement.labels[0].textContent") == "Settings"


def test_an_answer_without_a_review_has_no_button(
    operator: Operator, page: Page, stub: Stub, row: Row
) -> None:
    operator.edit(row)
    page.fill("Credential 1 of 1", "s3cret")
    stub.once("POST", "api/sources/check", Answer(200, {"now": operator.fake.now}))
    operator.press_main()
    text = opened(page)
    assert "The server's answer about these settings could not be read." in text
    assert CANNOT in text
    assert buttons(page) == ["Cancel"]


def test_a_source_that_the_person_adds_has_no_dialog(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    fill(operator, WIKI, access_token="s3cret")
    press(operator)
    page.wait_text("is approved.")
    assert CHECK not in operator.write_lines()
    assert not page.exists(DIALOG)


def test_only_the_settings_that_were_shown_count_as_shown(page: Page) -> None:
    """The fields that the dialog showed are not what the server has under the digest. No way
    through the form leads there, so this asks the function."""
    found = page.js(
        "import('/static/form_save.js').then(({ pinned }) =>"
        " [['a', 'a'], ['a', 'b'], [null, 'b'], [null, null]].map(([shown, saved]) =>"
        " pinned({ digest: 'd', shown, saved }).unconfirmed_shown))"
    )
    assert found == [True, False, False, False]


@pytest.mark.parametrize("place", ["top", "list", "object"])
def test_settings_that_the_page_would_change_are_not_confirmed(
    place: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    """``JSON.parse`` rounds the number, so the dialog would show another one."""
    number = 2**62 + 1
    held = {"top": number, "list": [1, [number]], "object": {"a": {"b": number}}}[place]
    row = draft(fake, {"seeds": [{"url": "https://docs.example.org/"}], "max_pages": held})
    row.connector_type = "web"
    row.approve()
    operator.edit(row)
    press(operator)
    page.wait_text("hold a number or a key that this page would change")
    assert not page.exists("dialog")
    operator.detail(row)
    page.click("Test connection")
    assert "The settings hold a number that this page cannot show exactly." in opened(page)
    assert buttons(page) == ["Cancel"]
    assert operator.writes() == []


UNSEEN = "a\u202eb\u200bc\u2028d\u2066e\u00a0f\u00adg\u3164h\U000e0041i\ufe0fj"
SHOWN = r"a\u202eb\u200bc\u2028d\u2066e\u00a0f\u00adg\u3164h\udb40\udc41i\ufe0fj"


@pytest.mark.parametrize("unconfirmed", [True, False])
def test_the_field_shows_what_hides_and_gives_back_the_same_settings(
    unconfirmed: bool, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    settings = {"base_url": "https://wiki.example.org", UNSEEN: [UNSEEN, 'q"\\u202e\\ \n', "  "]}
    row = draft(fake, settings)
    row.unconfirmed = unconfirmed
    operator.edit(row)
    text = page.value("Settings")
    assert text.count(SHOWN) == 2
    assert text.isascii()
    assert json.loads(text) == settings
    page.fill("Sync schedule", CRON)
    operator.press_main()
    if unconfirmed:
        opened(page)
        assert page.text(".settings-text") == text
        go_on(page)
    page.wait_text("client-draft is saved.")
    (sent,) = (each.json for each in operator.writes() if each.method == "PUT")
    assert sent["settings"] == settings == row.settings
