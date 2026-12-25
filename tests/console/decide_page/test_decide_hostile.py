"""Text that a client wrote is in its box alone, also where a person enters and decides (criterion
10): the card, every message, the labels and what is asked are those of a harmless request."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.console.decide_page.decider import CARD, LINE, Decider
from tests.console.fake_requests import ENABLE, RequestConsole
from tests.console.page import Page
from tests.console.request_page import test_request_hostile as pictures
from tests.console.request_page.test_request_hostile import (
    INSIDE,
    LEVELS,
    apart,
    ask_hostile,
)
from tests.console.review_support import WIKI, draft
from tests.console.stub import Answer, Stub, refusal
from tests.console.test_review_words import HOSTILE, PLAIN

BOX = ".request-fields .client-text"
# What stands in the end of the view, without what is in a box: its text, its elements and what
# they hold.
FRAME = """
(() => { const view = document.querySelector('.decide').cloneNode(true);
  view.querySelectorAll('.client-text').forEach(e => e.replaceWith('#'));
  return [view.textContent, [...view.querySelectorAll('*')].map(e => e.tagName
    + [...e.attributes].filter(a => !['id', 'aria-describedby', 'style', 'for'].includes(a.name))
      .map(a => a.name + '=' + a.value).join())]; })()
"""
NAMES = ["operator_token", "password_of_this_console", "access_token", "a" * 64]


def spoken(page: Page) -> list[tuple[str, str]]:
    """What a screen reader calls the fields and the buttons of the end of the view."""
    kinds = ("textbox", "button", "status", "heading")
    found = [(node["role"], node["name"]) for node in page.tree() if node["role"] in kinds]
    return found[found.index(("heading", "Enter the credentials")) :] if (
        "heading", "Enter the credentials") in found else found[-3:]  # fmt: skip


def ask_named(fake: RequestConsole, name: str, text: str) -> None:
    """Request 42 for a credential with this name, about a source with ``text`` at every place
    that takes one."""
    fake.asked.clear()
    fake.rows = [row for row in fake.rows if row.name == "issue-tracker"]
    row = draft(fake, {**WIKI, "token_ref": f"console:{name}", "note": text, text: 1})
    row.name = row.schedule = row.reconcile_schedule = text
    row.approved, row.stored = None, {f"console:{name}"}
    names = {"action": "approve", "references": [f"console:{name}"]}
    fake.outside = True  # a schedule and a name that no server of today has
    fake.ask(text, steps=[{"action": "credentials", "fields": [name]}, names, ENABLE])


def everything_said(person: Decider, stub: Stub) -> list[Any]:
    """The frame, the names and the messages, from the opening to the end."""
    page = person.page
    page.wait("document.querySelector('.decide')")
    person.pass_()
    found: list[Any] = [page.js(FRAME), spoken(page), person.offered()]
    page.focus(f"{CARD} .hold")
    page.js("document.querySelector($0).click()", f"{CARD} .hold")
    page.wait("document.querySelector('dialog')?.open")
    found += [page.text("dialog"), page.js("document.querySelector('dialog').ariaLabel")]
    page.click("Cancel", "dialog button")
    page.wait("!document.querySelector('dialog')")
    said = {
        "PUT": [None, refusal(422, "invalid", "x"), Answer(drop=True)],
        "POST": [refusal(409, "asker_off", "x"), Answer(503, {}), Answer(drop=True), None],
    }
    for method, answers in said.items():
        for answer in answers:
            if answer is not None:
                stub.once(method, ".*", answer)
            if method == "PUT":
                person.type("s3cret")
                person.store()
            else:
                person.reject()
            page.wait("!document.querySelector('.decide [aria-busy=true]')"
                      " && document.querySelector($0).textContent !== ''", LINE)  # fmt: skip
            page.quiet()
            person.pass_()
            found += [person.line(), page.js(FRAME), spoken(page), page.texts("#toasts")]
    return found


@pytest.mark.parametrize("group", range(3))
def test_the_words_are_those_of_a_harmless_request(
    group: int, person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    ask_named(fake, "token", PLAIN)
    person.request(42)
    harmless = everything_said(person, stub)
    cases = [*((kind, "token", HOSTILE[kind]) for kind in HOSTILE),
             *((name[:9], name, PLAIN) for name in NAMES)]  # fmt: skip
    for case, name, text in cases[group::3]:
        fake.begin(case)
        ask_named(fake, name, text)
        person.request(42)
        assert page.texts(BOX) == [f"console:{name}"], case
        assert page.texts(".request-fields label") == ["Credential 1 of 1"], case
        for found, same in zip(everything_said(person, stub), harmless, strict=True):
            assert found == same, case
        assert page.js("window.ran === undefined")


@pytest.mark.parametrize("width", [360, 1280])
def test_the_name_of_a_credential_draws_nothing_outside_its_box(
    width: int, person: Decider, page: Page, fake: RequestConsole, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask_named(fake, "a" * 64, PLAIN)
    page.size(width, 900)
    person.shows(42)
    page.js("document.activeElement.blur()")
    assert page.js(INSIDE, BOX)
    one_line = "(e => [e.getClientRects().length, e.offsetHeight < 30])(document.querySelector($0))"
    assert page.js(one_line, ".request-fields label") == [1, True]
    monkeypatch.setattr(pictures, "BOX", BOX)
    ink = ", ".join(f"{at} 0 currentColor" for at in ("0 -26px", "0 26px", "-40px 0", "40px 0"))
    style = "void (document.querySelector($0).style.cssText = $1)"
    before = pictures.around(page, 0)
    page.js(style, BOX, f"text-shadow: {ink}")
    kept = apart(pictures.around(page, 0), before)
    page.js(style, BOX, f"text-shadow: {ink}; contain: none; overflow: visible")
    leaked = apart(pictures.around(page, 0), before)
    assert kept <= LEVELS
    assert leaked >= 100


def test_a_name_that_is_no_name_has_no_field(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    for kind, text in HOSTILE.items():
        fake.begin(kind)
        ask_hostile(fake, text)
        person.shows(42)
        found = person.offered()
        assert (found["reject"], found["confirm"], found["fields"]) == ("on", None, None)
        assert page.js("document.querySelectorAll('.decide .client-text').length") == 0


# --- the form -------------------------------------------------------------------------------------


def _describing(page: Page) -> dict[str, str]:
    return {n["name"]: n["description"] for n in page.tree() if n["role"] == "textbox"
            and n["name"].startswith(("Credential", "Operator", "Access"))}  # fmt: skip


CHOSEN = "Whoever wrote the settings chose this name. Never enter the token of this console."


def test_the_label_in_the_form(
    person: Decider, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """The same for a source that nobody has confirmed, also after the first of two was stored; for
    every other one it is as before."""
    settings = {**WIKI, "token_ref": "console:operator_token", "key_ref": "console:access_token"}
    row = draft(fake, settings)
    row.approved, row.stored = None, set()
    person.edit(row)
    labels = ["Credential 1 of 2", "Credential 2 of 2"]
    fields = "#main .field:has(.secret)"
    boxes = f"{fields} .client-text"

    def told() -> list[Any]:
        return [page.texts(f"{fields} label"), page.texts(boxes),
                page.texts(f"{fields} .hint").count(CHOSEN)]  # fmt: skip

    names = page.texts(boxes)
    assert sorted(names) == ["console:access_token", "console:operator_token"]
    assert told() == [labels, names, 2]
    for name, text in _describing(page).items():
        assert name in labels
        assert CHOSEN in text
    person.type("one", 1, 2)
    person.type("two", 2, 2)
    gate = stub.hold("PUT", ".*/credentials/.*")
    second = stub.hold("PUT", ".*/credentials/.*", refusal(422, "invalid", "Not this.", "value"))
    person.press_main()
    page.wait("document.querySelector('dialog')?.open")
    page.click(None, "dialog .review-actions .primary")
    gate.wait_arrived()
    gate.release()
    second.wait_arrived()
    assert not row.unconfirmed
    assert told() == [labels, names, 2]
    second.release()
    page.wait_text("Not this.")
    assert told() == [labels, names, 2]
    page.fill("Settings", json.dumps({**settings, "note": 1}))  # the fields are looked at anew
    assert told() == [labels, names, 2]
    # Opened anew it is a source like every other.
    person.sources()
    person.edit(row)
    assert sorted(page.texts(f"{fields} label")) == ["Operator token", "access_token"]
    assert not page.exists(boxes)
    assert CHOSEN not in page.visible_text()


def test_the_dialog_of_the_form_is_as_before(
    person: Decider, page: Page, fake: RequestConsole
) -> None:
    """What this item shares with the older views: a removal keeps its words."""
    person.detail(fake.row("eng-wiki"))
    page.focus("#main .hold")
    page.js("document.querySelector('#main .hold').click()")
    page.wait("document.querySelector('dialog')?.open")
    assert "Remove eng-wiki?" in page.text("dialog")
    assert "request" not in page.text("dialog")
