"""The write-only field: its form, its value byte for byte, and where the value never is
(criterion 10)."""

from __future__ import annotations

import json
import re

import pytest

from tests.console.fake import FAILED, FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import PAGE, Answer, Stub, refusal
from tests.console.test_form import press
from tests.console.test_sign_in import everywhere

CANARY = "canary-credential-9f2b7c"
SETTINGS = {
    "token_ref": "console:token",
    "deep": [{"private_key_ref": "console:private_key"}],
    "odd_ref": "console:odd_9",
}
LABELS = ["Credential 1 of 3", "Credential 2 of 3", "Access token"]
# A synthetic value with the shape of a key file. It is no key.
SHAPED = (
    "  -----BEGIN SYNTHETIC TEXT-----\n"
    "bm90IGEga2V5\n"
    "\n"
    "\tpå två rader \U0001f511 e\u0301\n"
    "-----END SYNTHETIC TEXT-----  \n"
)


@pytest.fixture
def form(operator: Operator, fake: FakeConsole) -> Operator:
    row = Row("three", "github", dict(SETTINGS))
    fake.rows.append(row)
    operator.edit(row)
    return operator


def test_the_control_and_its_attributes(form: Operator, page: Page) -> None:
    fields = page.js(
        "[...document.querySelectorAll('.secret')].map(e => ({ tag: e.tagName,"
        " label: e.labels[0].textContent, names: e.getAttributeNames().sort(),"
        " values: ['autocomplete', 'spellcheck', 'autocapitalize', 'autocorrect',"
        " 'writingsuggestions'].map(n => e.getAttribute(n)),"
        " mask: getComputedStyle(e).webkitTextSecurity }))"
    )
    assert [field["label"] for field in fields] == LABELS
    for field in fields:
        assert field["tag"] == "TEXTAREA"
        assert field["mask"] == "disc"
        assert field["values"] == ["off", "false", "off", "off", "false"]
        assert field["names"] == sorted(
            [
                "autocomplete",
                "spellcheck",
                "autocapitalize",
                "autocorrect",
                "writingsuggestions",
                "id",
                "class",
                "aria-describedby",
            ]
        )
    styles = "".join(path.read_text(encoding="utf-8") for path in PAGE.glob("static/*.css"))
    assert re.search(
        r"@supports not \(-webkit-text-security: disc\) \{\s*[^{}]*\.secret[^{}]*,"
        r"\s*[^{}]*\.secret::selection \{ color: transparent; \}",
        styles,
    )


def test_nothing_comes_out_of_the_field(form: Operator, page: Page) -> None:
    page.fill("Access token", CANARY)
    page.js("document.activeElement.select()")
    for kind in ("copy", "cut"):
        # `execCommand` runs the browser's own copy, with its clipboard event.
        page.js(
            "(() => { window.data = null; document.addEventListener($0, (e) => {"
            " window.data = e.defaultPrevented; }, { once: true });"
            " document.execCommand($0); })()",
            kind,
        )
        assert page.js("window.data") is True
        assert page.value("Access token") == CANARY
    assert page.js(
        "!document.activeElement.dispatchEvent(new DragEvent('dragstart', { cancelable: true }))"
    )
    assert page.texts(".entered") == ["", "", "Entered"]
    assert CANARY not in page.visible_text()
    page.fill("Access token", "")
    assert page.texts(".entered") == ["", "", ""]


def test_the_value_arrives_as_it_is(form: Operator, page: Page, stub: Stub) -> None:
    page.fill("Credential 2 of 3", SHAPED)
    page.fill("Access token", " plain ")
    # Pasted text with CR LF: the text area itself gives LF.
    page.js(
        "(() => { const e = [...document.querySelectorAll('.secret')][0]; e.focus();"
        " const data = new DataTransfer(); data.setData('text/plain', 'a\\r\\nb\\r\\n');"
        " if (e.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true,"
        " cancelable: true }))) document.execCommand('insertText', false, 'a\\r\\nb\\r\\n'); })()"
    )
    press(form)
    values = {
        request.path.rsplit("/", 1)[1]: request.json["value"]
        for request in stub.writes()
        if "/credentials/" in request.path
    }
    assert values == {"odd_9": "a\nb\n", "private_key": SHAPED, "token": " plain "}


@pytest.mark.parametrize(
    ("script", "text"),
    [
        ("'  \\n\\t '", "This value is only blanks."),
        ("'a\\u0000b'", "This value holds a character that cannot be stored."),
        ("'a\\ud800b'", "This value holds a broken character."),
        ("'\\u00e5'.repeat(32769)", "This value is too long: at most 65536 bytes."),
    ],
)
def test_values_that_are_refused_in_the_page(
    script: str, text: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    operator.edit(fake.row("platform-repos"))
    page.fill("Access token", "x")
    page.js(f"(() => {{ document.querySelector('.secret').value = {script}; }})()")
    press(operator)
    page.wait_text(text)
    assert operator.writes() == []
    assert page.js("document.activeElement.className") == "secret"


def test_the_longest_value_is_sent(operator: Operator, page: Page, fake: FakeConsole) -> None:
    operator.edit(fake.row("platform-repos"))
    page.fill("Access token", "x")
    page.js("(() => { document.querySelector('.secret').value = '\\u00e5'.repeat(32768); })()")
    press(operator)
    assert operator.writes()[0].json["value"] == "å" * 32768


@pytest.mark.parametrize(
    "path", ["works", "503", "lost", "changed", "422", "approve-fails", "test-fails", "401"]
)
def test_the_canary_is_in_one_request_and_nowhere_else(
    path: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("eng-wiki")
    operator.edit(row)
    page.fill("Access token", CANARY)
    credential = "api/sources/[^/]+/credentials/token"
    scripts = {
        "503": Answer(503, {}),
        "lost": Answer(200, b""),
        "changed": refusal(409, "changed", "Changed."),
        "422": refusal(422, "invalid", "This value cannot be stored.", "value"),
        "401": Answer(401, {}),
    }
    if path == "approve-fails":
        stub.once("POST", ".*/approve", Answer(500, b""))
    if path == "test-fails":
        fake.report = FAILED
    gate = stub.hold("PUT", credential, scripts.get(path))
    operator.press_main()
    gate.wait_arrived()
    # Right after the request was made, before any answer.
    assert CANARY not in everywhere(page)
    assert page.value("Access token") == ""
    gate.release()
    page.quiet()
    operator.page.wait("true")
    assert CANARY not in everywhere(page)
    if path in ("works", "test-fails"):
        press(operator)
        page.wait_text("Test passed" if path == "works" else "Test failed")
        assert CANARY not in everywhere(page)
    holding = [request for request in stub.requests if CANARY in request.body.decode()]
    assert [(request.method, request.json["value"]) for request in holding] == [("PUT", CANARY)]
    assert not any(CANARY in json.dumps(r.headers) + r.path for r in stub.requests)


@pytest.mark.parametrize("how", ["leave", "sign-out", "401", "name-gone"])
def test_a_typed_value_that_was_not_sent_is_cleared(
    how: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("eng-wiki").approve()
    operator.edit(row)
    page.fill("Sync schedule", "9 9 * * *")
    page.fill("Access token", CANARY)
    page.js("(() => { window.kept = new WeakRef(document.querySelector('.secret')); })()")
    if how == "leave":
        operator.sources()
    elif how == "sign-out":
        page.click("Sign out")
        page.wait("document.querySelector('.sign-in')")
    elif how == "name-gone":
        page.fill("Settings", "{}")
    else:
        stub.once("PUT", ".*", Answer(401, {}))
        operator.press_main()
        page.wait("document.querySelector('dialog .sign-in')")
        assert page.value("Sync schedule") == "9 9 * * *"
    assert page.js("(window.kept.deref()?.value ?? '') === ''")
    assert CANARY not in everywhere(page)
    assert not any(CANARY in request.body.decode() for request in stub.requests)


CHOSEN = "Whoever wrote the settings chose this name. Never enter the token of this console."
THREE = {
    "base_url": "https://wiki.example.org",
    "a_ref": "console:operator_token",
    "b_ref": "console:token",
    "c_ref": "console:your_password",
}
FIELDS = "#main .field:has(.secret)"
NAMED = ["console:operator_token", "console:your_password"]
NUMBERS = ["Credential 1 of 3", "Credential 2 of 3", "Credential 3 of 3"]
CONFIRMED = ["Credential 1 of 3", "Access token", "Credential 3 of 3"]


def told(page: Page) -> list[object]:
    """The labels, the names in a box and how often the warning stands."""
    return [
        page.texts(f"{FIELDS} label"),
        page.texts(f"{FIELDS} .client-text"),
        page.texts(f"{FIELDS} .hint").count(CHOSEN),
    ]


def test_no_name_that_the_settings_chose_is_a_label(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    """``docs/work/M13-25.md``, amendment 3: in the form of an unconfirmed source, of a confirmed
    one and of a new one."""
    row = Row("three", settings=THREE, unconfirmed=True)
    fake.rows.append(row)
    operator.edit(row)
    unconfirmed = [NUMBERS, ["console:operator_token", "console:token", NAMED[1]], 3]
    assert told(page) == unconfirmed
    page.fill("Credential 2 of 3", "synthetic")
    operator.press_main()
    page.quiet()
    operator.idle()
    assert told(page)[0] == NUMBERS  # what was decided when the form was filled stays
    operator.sources()
    operator.edit(row)
    row.unconfirmed = False
    operator.sources()
    operator.edit(row)
    assert told(page) == [CONFIRMED, NAMED, 2]
    operator.add()
    page.fill("Settings", json.dumps(THREE))
    assert told(page) == [CONFIRMED, NAMED, 2]


def test_token_alone_of_an_unconfirmed_source_has_a_number(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    settings = {"base_url": "https://wiki.example.org", "b_ref": "console:token"}
    row = Row("one", settings=settings, unconfirmed=True)
    fake.rows.append(row)
    operator.edit(row)
    assert told(page) == [["Credential 1 of 1"], ["console:token"], 1]
