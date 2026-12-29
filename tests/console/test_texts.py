"""The names, the hints and the refused entries that the page shows (``docs/work/M13-12.md``
criteria 3, 5 and 6)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.console.fake import FAILED, PASSED, FakeConsole
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Stub, refusal
from tests.console.test_form import bodies, fill, press
from tests.console.test_look import low_contrast

OK, NEUTRAL, BAD = (
    ["rgb(15, 92, 44)", "rgb(223, 243, 230)"],
    ["rgb(59, 57, 66)", "rgb(230, 228, 234)"],
    ["rgb(143, 36, 29)", "rgb(253, 224, 222)"],
)
EMPTY = "Nothing is stored yet. Enter the value."
STORED = "Stored on {}. Enter a value to replace it."
UNAPPROVED = (
    "Stored, not approved for these settings. If you do not know for which address it was entered, "
    "enter it again."
)
BEFORE_IT, NOW = "22 December 2026, 14:35 UTC", "22 December 2026, 14:38 UTC"  # of the fake
ALOUD = "A screen reader may read this value aloud."


def test_a_name_that_would_reorder_the_lists(operator: Operator, page: Page) -> None:
    placed = "team\u202egnp.nekot"
    fill(operator, {"token_ref": "console:token", "key_ref": placed}, access_token="s3cret")
    shown = "team[U+202E]gnp.nekot"
    assert page.texts("#main ul.names li") == [
        f"{shown}: a file placed by the operator",
        "console:token",
        shown,
    ]
    assert "\u202e" not in "".join(page.texts("#main .names, #main .secondary, #main .hint"))
    press(operator)
    page.wait_text("approved.")
    assert bodies(operator)[0]["settings"]["key_ref"] == placed
    assert bodies(operator)[-1]["references"] == ["console:token", placed]


def _described(page: Page) -> dict[str, str]:
    return {
        node["name"]: node["description"]
        for node in page.tree()
        if node["role"] == "textbox" and node["name"] in ("Access token", "Credential 1 of 2")
    }


CHOSEN = "Whoever wrote the settings chose this name. Never enter the token of this console."


def test_both_hints_describe_every_credential_field(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("platform-repos")  # its token is stored
    row.settings["private_key_ref"] = "console:private_key"
    operator.edit(row)
    earlier, own = (f"{UNAPPROVED} It was stored on {at}." for at in (BEFORE_IT, NOW))
    rest = {"Access token": f"{earlier} {ALOUD}", "Credential 1 of 2": f"{CHOSEN} {EMPTY} {ALOUD}"}
    assert _described(page) == rest
    hints = "#main .field:has(.secret) .hint"
    assert page.texts(hints) == [CHOSEN, EMPTY, ALOUD, earlier, ALOUD]
    # An error of the page at the empty field.
    press(operator)
    assert _described(page) == rest | {
        "Credential 1 of 2": f"Enter a value. {CHOSEN} {EMPTY} {ALOUD}"
    }
    # A refusal of the server at the stored one.
    page.fill("Credential 1 of 2", "one")
    page.fill("Access token", "two")
    assert _described(page) == rest
    stub.once("PUT", ".*/token", refusal(422, "invalid", "Not this value.", "value"))
    press(operator)
    assert _described(page) == {
        "Access token": f"Not this value. {earlier} {ALOUD}",
        "Credential 1 of 2": f"{CHOSEN} {own} {ALOUD}",
    }
    assert page.texts(hints) == [CHOSEN, own, ALOUD, earlier, ALOUD]
    page.fill("Access token", "three")
    press(operator)  # the second value is taken now, and both are approved
    page.wait_text("approved.")
    assert page.texts(hints) == [CHOSEN, *[STORED.format(NOW), ALOUD] * 2]
    for dark in (False, True):
        page.media(dark=dark)
        assert low_contrast(page) == []
        looks = page.js(
            "[...new Set([...document.querySelectorAll('#main .hint')].filter(e =>"
            " e.checkVisibility()).map(e => (s => s.color + s.fontSize)(getComputedStyle(e))))]"
        )
        assert len(looks) == 1


BEFORE = "Test passed: 12 collections found, 5 of 5 sample items readable."
AFTER = " Nothing was stored."
MARKUP = "<img src=x>\u202egnp"
REFUSED: dict[str, tuple[dict[str, Any], str]] = {
    "nothing": ({"refused": {}}, ""),
    "one": ({"refused": {"path": 3}}, "path 3"),
    "seven": (
        {"refused": {"a": 1, "b": 7, "c": 3, "d": 6, "e": 2, "f": 5, "g": 4}},
        "b 7, d 6, f 5, g 4, c 3",
    ),
    # In UTF-16 order the astral name would come before the one at U+FF21.
    "equal": (
        {"refused": {"\U00010400": 2, "title": 2, "\uff21": 2, "path": 2, "pat": 2}},
        "pat 2, path 2, title 2, \uff21 2, \U00010400 2",
    ),
    "malformed": (
        {"refused": {"a": 0, "b": -1, "c": 1.5, "d": "4", "e": None, "f": [2], "g": True, "h": 1}},
        "h 1",
    ),
    "only-malformed": ({"refused": {"a": 0, "b": "4"}}, ""),
    "no-object": ({"refused": [3]}, ""),
    "null": ({"refused": None}, ""),
    "markup": ({"refused": {MARKUP: 2}}, "<img src=x>[U+202E]gnp 2"),
}


def _show(operator: Operator, view: str) -> None:
    row = operator.fake.row("platform-repos")
    (operator.detail if view == "detail" else operator.edit)(row)


def _box(page: Page) -> tuple[str, list[str]]:
    page.wait("document.querySelector('.report').textContent.startsWith('Test ')")
    look = page.js(
        "(s => [s.color, s.backgroundColor])(getComputedStyle(document.querySelector('.report')))"
    )
    return page.text(".report"), look


@pytest.mark.parametrize("view", ["detail", "form"])
def test_the_refused_entries_of_a_passed_test(
    view: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    for name, (change, counts) in REFUSED.items():
        fake.report = PASSED | change
        operator.sources()
        _show(operator, view)
        page.click("Test connection")
        text, look = _box(page)
        refused = f" Some entries were refused and would not be synced ({counts})."
        assert text == BEFORE + (refused if counts else "") + AFTER, name
        assert look == (NEUTRAL if counts else OK), name
        assert not page.js("!!document.querySelector('.report *')")
        if view == "form":
            operator.idle()
            assert operator.main_button() == "Back to the source"


@pytest.mark.parametrize("view", ["detail", "form"])
def test_every_entry_refused_and_a_failed_test(
    view: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    fake.report = PASSED | {
        "collections": 1,
        "items": {},
        "changes": {},
        "sampled": 0,
        "outcomes": {},
        "refused": {"title": 9, "path": 40},
    }
    _show(operator, view)
    page.click("Test connection")
    assert _box(page) == (
        "Test passed: 1 collection found, 0 of 0 sample items readable. Some entries were refused"
        " and would not be synced (path 40, title 9). Nothing was stored.",
        NEUTRAL,
    )
    # A failed test says why it failed, in its own colours.
    fake.report = FAILED | {"refused": {"path": 3}}
    operator.sources()
    _show(operator, view)
    page.click("Test connection")
    text, look = _box(page)
    assert text.startswith("Test failed. ")
    assert "refused" not in text
    assert look == BAD


def test_the_form_goes_on_to_the_switch_with_refused_entries(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    fake.report = PASSED | {"refused": {"path": 1}}
    operator.edit(fake.row("eng-wiki").approve())
    press(operator)
    page.wait_text("Some entries were refused and would not be synced (path 1).")
    assert operator.main_button() == "Switch on"
    assert not page.exists("button", "Switch on anyway")
