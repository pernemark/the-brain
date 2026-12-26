"""Sources whose settings nobody has confirmed, and the dialog that shows them (M13-31)."""

from __future__ import annotations

import copy
from typing import Any

from tests.console.fake import FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_check import review as problems

DIALOG = "dialog.review-dialog"
GO = f"{DIALOG} .review-actions .primary"
HOLD = f"{DIALOG} .hold"
BOX = f"{DIALOG} .client-text"
ADDED = "Added over MCP. Nobody has confirmed its settings yet."
CANNOT = "So these settings cannot be confirmed here. Change them in the form."
WIKI: dict[str, Any] = {
    "base_url": "https://wiki.example.org",
    "token_ref": "wiki_token",
    "spaces": [{"key": "ENG"}],
}
OTHER = "team-wiki"
# The page's hold of 1.4 seconds is ended by the test, so that no speed of a machine decides it.
CAUGHT_HOLDS = """
(() => { const [set, clear] = [window.setTimeout, window.clearTimeout]; window.holds = new Map();
  window.setTimeout = (run, ms, ...rest) => { if (ms !== 1400) return set(run, ms, ...rest);
    window.holds.set(-window.holds.size - 1000, run); return -window.holds.size - 999; };
  window.clearTimeout = (id) => { if (!window.holds.delete(id)) clear(id); }; })()
"""


def draft(fake: FakeConsole, settings: Any = None, **more: Any) -> Row:
    """What a client added, approved so that its switch can be used."""
    given = {"connector_type": "confluence", "state": "draft", **more}
    row = Row("client-draft", settings=copy.deepcopy(settings or WIKI), **given).approve()
    row.unconfirmed = True
    fake.rows.append(row)
    return row


def origin(host: str = "wiki.example.org", **more: Any) -> dict[str, Any]:
    return {"scheme": "https", "host": host, "port": 443, "subdomains": False, **more}


def user(name: str = OTHER, **more: Any) -> dict[str, Any]:
    """Another source that uses the credential."""
    return {
        "id": "7f0c1f0e-6f0a-4f5b-9a55-0d5f5a0f3c11",
        "name": name,
        "name_cut": False,
        "state": "on",
        "current": True,
        "addresses": [origin("known.example.org")],
        "addresses_more": 0,
        **more,
    }


def reviewed(row: Row, *, valid: bool = True, **changes: Any) -> dict[str, Any]:
    """The server's ``review`` of the row from now on, with ``changes``. Without ``valid`` it is
    one that no server of today gives."""
    found = {**copy.deepcopy(row.review()), **changes}
    assert (problems(found) == []) is valid
    row.shown = {"review": found}
    return found


def used(row: Row, use: str, *users: dict[str, Any], more: int = 0, valid: bool = True) -> None:
    """The one credential of the row has this ``use``."""
    entry = {"name": "wiki_token", "use": use, "used_by": list(users), "more": more}
    reviewed(row, credentials=[entry], valid=valid)


def opened(page: Page) -> str:
    """Wait for the dialog, and give all its text."""
    page.wait("document.querySelector($0)?.open", DIALOG)
    return page.text(DIALOG)


def gone(page: Page) -> None:
    page.wait("!document.querySelector('dialog')")


def buttons(page: Page) -> list[str]:
    return page.texts(f"{DIALOG} button")


def go_on(page: Page) -> None:
    page.click(None, GO)
    gone(page)


def catch_holds(page: Page) -> None:
    page.js(CAUGHT_HOLDS)


def end_hold(page: Page) -> int:
    """The time of every hold that goes on is over. Gives how many there were."""
    return int(page.js("[...window.holds.values()].map(run => run()).length"))


FORM_HOLD = "#main .actions .hold"


def let_it_go(page: Page) -> str:
    """The form's own button is held until its time is over (``docs/work/M13-41.md`` decision 5),
    after :func:`catch_holds`. Gives the sentence under it."""
    page.wait("document.querySelector($0)", FORM_HOLD)
    said = page.text("#main .actions + .is-alarm")
    x, y = page.point(FORM_HOLD)
    page.mouse("mouseMoved", x, y)
    page.mouse("mousePressed", x, y)
    assert end_hold(page) == 1
    page.mouse("mouseReleased", x, y)
    return said


def act(operator: Operator, view: str, row: Row) -> None:
    """The click of a person: on the switch in the list or the detail, or on the test."""
    if view == "list":
        operator.flip(row.name)
    elif view == "detail":
        operator.page.click(None, ".switch")
    else:
        operator.page.click("Test connection")


def shows(operator: Operator, view: str, row: Row) -> None:
    """The view, loaded now; the requests so far are forgotten."""
    if view == "list":
        operator.sources_again()
    else:
        operator.sources_again()
        operator.detail(row)
    operator.stub.forget()


def confirming(digest: str, *, shown: bool = True) -> dict[str, Any]:
    return {"expected_digest": digest, "unconfirmed_shown": shown}
