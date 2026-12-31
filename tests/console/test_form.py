"""Adding and editing a source: the exact requests and what is refused first (criterion 9)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

import pytest

from tests.console.fake import FAILED, FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Answer, Stub, refusal

ONE = "api/sources/{id}"
CHANGED = (
    "This source has changed since this form was filled, or an answer was lost. Load the current "
    "settings to see what is saved and approved. A stored credential may have been entered for "
    "other settings: when you are not sure, enter it again."
)
CHECK = "POST api/sources/check"
CREATE = "POST api/sources"
UPDATE = f"PUT {ONE}"
APPROVE = f"POST {ONE}/approve"
TOKEN, KEY = f"PUT {ONE}/credentials/token", f"PUT {ONE}/credentials/private_key"
WIKI: dict[str, Any] = {
    "base_url": "https://wiki.example.org",
    "token_ref": "console:token",
    "spaces": [{"key": "ENG"}],
}
APP: dict[str, Any] = {
    "app_id": 7,
    "parts": [{"private_key_ref": "console:private_key"}, {"token_ref": "console:token"}],
    "other_ref": "console:token",
}


def fill(operator: Operator, settings: object, **fields: str) -> None:
    """A new source ``new-one`` with these settings and credentials."""
    page = operator.page
    operator.add()
    page.fill("Name", "new-one")
    page.fill("Sync schedule", "0 * * * *")
    page.fill("Settings", settings if isinstance(settings, str) else json.dumps(settings))
    for label, value in fields.items():
        page.fill(label.replace("_", " ").capitalize(), value)


def press(operator: Operator) -> None:
    operator.press_main()
    operator.page.quiet()
    operator.idle()


def bodies(operator: Operator) -> list[Any]:
    """What each write says, apart from the state of the source."""
    return operator.said()


def test_a_new_source_with_one_credential(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    fill(operator, WIKI, access_token="s3cret")
    assert page.texts("#main ul.names li") == ["console:token"]
    assert operator.main_button() == "Save and approve credential"
    press(operator)
    page.wait_text("new-one is saved and its credential is approved.")
    row = fake.row("new-one")
    assert operator.write_lines() == [CREATE, TOKEN, APPROVE]
    digest = row.digest
    assert bodies(operator) == [
        {
            "name": "new-one",
            "connector_type": "confluence",
            "schedule": "0 * * * *",
            "reconcile_schedule": None,
            "settings": WIKI,
        },
        {"expected_digest": digest, "unconfirmed_shown": False, "value": "s3cret"},
        {"expected_digest": digest, "unconfirmed_shown": False, "references": ["console:token"]},
    ]
    # The page is now the edit form of the source, and goes on.
    assert page.js("location.hash") == f"#/sources/{row.id}/edit"
    assert page.text("#band h1") == "Edit new-one"
    assert page.js("[...document.querySelectorAll('input')].slice(0, 2).every(e => e.readOnly)")
    assert (
        "Stored on 22 December 2026, 14:38 UTC. Enter a value to replace it." in page.visible_text()
    )
    assert operator.main_button() == "Test connection"
    press(operator)
    page.wait_text("Test passed: 12 collections found")
    assert operator.main_button() == "Switch on"
    press(operator)
    page.wait_text("new-one is on. Its first sync starts shortly.")
    assert operator.write_lines()[3:] == [f"POST {ONE}/test", f"POST {ONE}/enable"]
    assert operator.main_button() == "Back to the source"
    press(operator)
    page.wait("location.hash === $0", f"#/sources/{row.id}")


def test_two_credentials_in_order(operator: Operator, page: Page, fake: FakeConsole) -> None:
    fill(operator, APP, credential_1_of_2="the key", access_token="the token")
    press(operator)
    page.wait_text("approved.")
    assert operator.write_lines() == [CREATE, KEY, TOKEN, APPROVE]
    assert bodies(operator)[1]["value"] == "the key"
    assert bodies(operator)[2]["value"] == "the token"
    assert bodies(operator)[3]["references"] == ["console:private_key", "console:token"]
    assert fake.row("new-one").credential_state(True) == "ready"


def test_no_credential_and_a_placed_file(operator: Operator, page: Page) -> None:
    fill(operator, {"seeds": []})
    page.wait_text("No credential needed.")
    assert not page.exists(".secret")
    assert operator.main_button() == "Save"
    press(operator)
    page.wait_text("new-one is saved.")
    assert operator.write_lines() == [CREATE]
    operator.stub.forget()
    operator.fake.rows.pop()
    fill(operator, {"auth": {"credential_ref": "team_token"}})
    page.wait_text("team_token: a file placed by the operator")
    assert not page.exists(".secret")
    press(operator)
    page.wait_text("approved.")
    assert operator.write_lines() == [CREATE, APPROVE]
    assert bodies(operator)[1]["references"] == ["team_token"]


def test_editing_only_what_changed(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("platform-repos")
    digest = row.digest
    operator.edit(row)
    assert operator.main_button() == "Test connection"
    page.fill("Access token", "rotated")
    assert operator.main_button() == "Save and approve credential"
    press(operator)
    assert operator.write_lines() == [TOKEN]
    assert bodies(operator) == [
        {"expected_digest": digest, "unconfirmed_shown": False, "value": "rotated"}
    ]
    assert operator.main_button() == "Test connection"
    press(operator)
    page.wait_text("Test passed")
    assert operator.main_button() == "Back to the source"  # it is on already
    stub.forget()
    page.fill("Sync schedule", "*/20 * * * *")
    assert page.text(".report") == ""
    press(operator)
    page.wait_text("approved.")
    assert operator.write_lines() == [UPDATE, APPROVE]
    assert bodies(operator)[0] == {
        "expected_digest": digest,
        "unconfirmed_shown": False,
        "schedule": "*/20 * * * *",
        "reconcile_schedule": "0 2 * * *",
        "settings": row.settings,
    }
    assert bodies(operator)[1]["expected_digest"] == row.digest != digest
    stub.forget()
    page.fill("Settings", json.dumps({**row.settings, "organisations": []}))
    page.fill("Sync schedule", "")
    press(operator)
    assert operator.write_lines() == [CHECK, UPDATE, APPROVE]
    assert bodies(operator)[1]["schedule"] is None
    assert row.settings["organisations"] == []
    stub.forget()
    # Changed and changed back: nothing to send.
    page.fill("Sync schedule", "1")
    page.fill("Sync schedule", "")
    press(operator)
    assert operator.write_lines() == []
    assert operator.main_button() == "Test connection"


def test_a_failed_test_can_be_passed_over(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    fake.report = FAILED
    row = fake.row("eng-wiki").approve()
    operator.edit(row)
    assert operator.main_button() == "Test connection"
    assert not page.exists("button", "Switch on anyway")
    press(operator)
    page.wait_text("Test failed. The credential could not be read.")
    assert operator.main_button() == "Test connection"
    page.click("Switch on anyway")
    page.wait_text("eng-wiki is on.")
    assert operator.write_lines() == [f"POST {ONE}/test", f"POST {ONE}/enable"]


# Each call failing in turn, then pressing again.

SCRIPT = [CREATE, KEY, TOKEN, APPROVE]
FAILURES = {
    "503": Answer(503, {}),
    "422": refusal(422, "invalid", "This cannot be used.", None),
    "lost": Answer(drop=True),
}


@pytest.mark.parametrize("failing", range(4))
@pytest.mark.parametrize("how", list(FAILURES))
def test_a_failing_call_and_pressing_again(
    failing: int, how: str, operator: Operator, page: Page, stub: Stub
) -> None:
    fill(operator, APP, credential_1_of_2="the key", access_token="the token")
    method, path = SCRIPT[failing].split(" ")
    pattern = path.replace("{id}", "[^/]+")
    stub.once(method, pattern, FAILURES[how])
    press(operator)
    page.wait("document.querySelector('.toast.is-failure')")
    done = SCRIPT[: failing + 1]
    assert operator.write_lines() == done
    stub.forget()
    # The credentials that were sent are gone from the form; the others are kept.
    sent = {1: ["", "the token"], 2: ["", ""], 3: ["", ""]}.get(failing, ["the key", "the token"])
    assert [page.value("Credential 1 of 2"), page.value("Access token")] == sent
    if failing in (1, 2):
        field = "Credential 1 of 2" if failing == 1 else "Access token"
        assert page.js("document.activeElement.labels[0].textContent") == field
        press(operator)  # an empty field that is not stored sends nothing
        assert operator.write_lines() == []
        page.fill(field, "typed again")
    press(operator)
    page.wait_text("approved.")
    assert (
        operator.write_lines()
        == {
            0: SCRIPT,
            1: [KEY, TOKEN, APPROVE],
            2: [TOKEN, APPROVE],
            3: [APPROVE],
        }[failing]
    )


def test_a_create_that_arrived_but_whose_answer_was_lost(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    def lost(request: Any) -> Answer:
        fake(request)
        return Answer(200, b"")

    fill(operator, WIKI, access_token="s3cret")
    stub.once("POST", "api/sources", lost)
    press(operator)
    page.wait_text("could not be read")
    press(operator)
    page.wait_text("This name is taken.")
    assert operator.write_lines() == [CREATE, CREATE]
    assert page.js("document.activeElement.labels[0].textContent") == "Name"


# Refused before any request.

BIG = json.dumps(WIKI)[:-1]


@pytest.mark.parametrize(
    ("settings", "text"),
    [
        ("", "not valid JSON"),
        ("{", "not valid JSON"),
        ("{'a': 1}", "not valid JSON"),
        ("[]", "must be one JSON object"),
        ('"text"', "must be one JSON object"),
        ("null", "must be one JSON object"),
        (BIG + ', "n": 1e400}', "The number 1e400 would be changed."),
        (BIG + ', "n": 1e-400}', "The number 1e-400 would be changed."),
        (BIG + ', "n": 9007199254740993}', "9007199254740993 would be changed."),
        (BIG + ', "n": [-0.12345678901234567]}', "would be changed."),
        (BIG + ', "spaces": []}', 'The key "spaces" is twice in one object.'),
        (BIG + ', "sp\\u0061ces": []}', 'The key "spaces" is twice in one object.'),
        (BIG + ', "x": [{"a": {"b": 1, "c": 2, "b": 3}}]}', 'The key "b" is twice'),
        ('{"token_ref": "console:"}', "A credential name is console:"),
        ('{"token_ref": "console:Token"}', "A credential name is console:"),
        ('{"a": [{"x_ref": "console:../b"}]}', "A credential name is console:"),
        ('{"token_ref": "console:a' + "b" * 64 + '"}', "A credential name is console:"),
    ],
)
def test_settings_that_are_refused_in_the_page(
    settings: str, text: str, operator: Operator, page: Page
) -> None:
    fill(operator, WIKI, access_token="s3cret")
    page.fill("Settings", settings)
    press(operator)
    page.wait_text(text)
    assert operator.writes() == []
    assert page.js("document.activeElement.labels[0].textContent") == "Settings"
    assert page.js("document.activeElement.getAttribute('aria-invalid')") == "true"


def test_settings_that_are_not_refused(operator: Operator, page: Page, fake: FakeConsole) -> None:
    settings = (
        '{"a": 0, "b": 0.0, "c": -1.5e3, "d": 123456789012345, "e": {"a": "1e400, {\\"a\\": 1}"},'
        ' "f": [{"a": 1}, {"a": 2}], "note": "console:Not A Name", "__proto__": {"a": 1},'
        ' "x_ref": 5}'
    )
    fill(operator, settings)
    press(operator)
    page.wait_text("new-one is saved.")
    assert fake.row("new-one").settings == json.loads(settings)
    assert "console" not in page.text("#main .names")


def test_the_other_fields_that_are_refused(operator: Operator, page: Page) -> None:
    fill(operator, WIKI)
    press(operator)
    page.wait_text("Enter a value.")
    page.fill("Name", " ")
    press(operator)
    page.wait_text("Enter a name.")
    assert operator.writes() == []


def test_templates_replace_only_unchanged_settings(operator: Operator, page: Page) -> None:
    def choose(kind: str) -> None:
        page.js(
            "(() => { const e = document.querySelector('select'); e.value = $0;"
            " e.dispatchEvent(new Event('input', { bubbles: true }));"
            " e.dispatchEvent(new Event('change', { bubbles: true })); })()",
            kind,
        )

    operator.add()
    assert page.js("[...document.querySelectorAll('option')].map(e => e.textContent)") == [
        "Confluence",
        "Confluence Cloud",
        "File share",
        "GitHub",
        "Jira",
        "Jira Cloud",
        "Web",
    ]
    first = page.value("Settings")
    choose("web")
    web = page.value("Settings")
    assert "seeds" in web != first
    page.fill("Settings", web + " ")
    choose("jira")
    assert page.value("Settings") == web + " "


# The pinned digest.


def elsewhere(row: Row) -> None:
    """Someone changes the address the credential goes to, and approves it."""
    row.settings = {**row.settings, "base_url": "https://other.example.org"}
    row.approve()


@pytest.mark.parametrize("checks", [True, False], ids=["checking", "not-checking"])
@pytest.mark.parametrize("when", ["after-load", "after-put", "between"])
def test_a_change_elsewhere_stops_the_sequence(
    when: str, checks: bool, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    fake.checks_digest = checks
    row = Row("shared", settings={**WIKI, "key_ref": "console:key"})
    fake.rows.append(row)
    operator.edit(row)
    page.fill("Access token", "for-the-old-address")
    page.fill("Credential 1 of 2", "another")
    if when != "after-load":
        page.fill("Sync schedule", "5 5 * * *")

    def after(reply: Callable[[Any], Answer]) -> Callable[[Any], Answer]:
        def answer(request: Any) -> Answer:
            result = reply(request)
            elsewhere(row)
            return result

        return answer

    if when == "after-load":
        elsewhere(row)
    elif when == "after-put":
        stub.once("PUT", "api/sources/[^/]+", after(fake))
    else:
        stub.once("PUT", ".*/credentials/key", after(fake))
    press(operator)
    page.wait_text("changed")
    lines = operator.write_lines()
    first, second = f"PUT {ONE}/credentials/key", f"PUT {ONE}/credentials/token"
    expected = {
        "after-load": [first],
        "after-put": [UPDATE, first],
        "between": [UPDATE, first, second],
    }[when]
    assert lines == expected
    assert row.digest not in json.dumps(bodies(operator))
    # The text stays, and nothing goes on until the current settings are loaded.
    if when != "after-load":
        assert page.value("Sync schedule") == "5 5 * * *"
    assert "wiki.example.org" in page.value("Settings")
    press(operator)
    assert operator.write_lines() == expected
    page.click("Load the current settings")
    page.wait(
        "[...document.querySelectorAll('textarea')].some(e => "
        "e.value.includes('other.example.org'))"
    )
    operator.idle()
    assert not page.exists("button", "Load the current settings")
    page.fill("Access token", "for-the-new-address")
    stub.forget()
    press(operator)
    assert operator.write_lines() == [second]
    assert bodies(operator)[0]["expected_digest"] == row.digest


def test_an_approval_that_answers_another_digest(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("eng-wiki")
    operator.edit(row)
    page.fill("Access token", "s3cret")
    other = fake.row("platform-repos").detail()
    stub.once(
        "POST",
        ".*/approve",
        lambda _: Answer(
            200,
            {
                "now": fake.now,
                "source": {
                    **row.detail(),
                    "credential_state": "ready",
                    "settings_digest": other["settings_digest"],
                },
            },
        ),
    )
    press(operator)
    page.wait_text(CHANGED)
    assert operator.main_button() == "Save and approve credential"


def test_no_other_answer_gives_the_form_a_digest(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    """A server that does not check answers the switch after a change elsewhere; the digest of the
    form stays, and every request has it."""
    row = fake.row("eng-wiki").approve()
    operator.edit(row)
    digest = row.digest
    press(operator)
    page.wait_text("Test passed")
    elsewhere(row)
    fake.checks_digest = False
    press(operator)
    page.wait_text("eng-wiki is on.")
    fake.checks_digest = True
    page.tick()
    page.quiet()
    page.fill("Access token", "late")
    press(operator)
    assert {body["expected_digest"] for body in bodies(operator)} == {digest} != {row.digest}
    page.wait_text(CHANGED)


def test_without_credential_entry_there_is_no_field(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    fake.entry = False
    fill(operator, WIKI)
    page.wait_text("This deployment takes no credential in the browser.")
    assert not page.exists(".secret")
    press(operator)
    assert operator.writes() == []
    page.fill("Settings", json.dumps({**WIKI, "token_ref": "wiki_token"}))
    press(operator)
    page.wait_text("approved.")
    assert operator.write_lines() == [CREATE, APPROVE]
    operator.edit(fake.row("platform-repos"))
    assert not page.exists(".secret")


def test_stored_settings_that_the_page_would_change(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    row = Row("big-ids", "github", {"organisations": [{"login": "a", "id": 2**62 + 1}]})
    fake.rows.append(row)
    operator.edit(row)
    page.fill("Sync schedule", "1 1 * * *")
    press(operator)
    assert re.search("hold a number or a key that this page would change", page.visible_text())
    assert operator.writes() == []
