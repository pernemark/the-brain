"""The list and the view by the keyboard, for a screen reader, their contrast and their width
(criterion 10)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.console.fake_requests import ENABLE, SET_UP, TEST, RequestConsole, result
from tests.console.page import Page
from tests.console.request_page.reader import CHANGED, NOTICE, SHOW_NOW, Reader
from tests.console.request_page.test_request import WHOLE, ask_draft
from tests.console.review_support import origin, reviewed, user
from tests.console.stub import Stub
from tests.console.test_look import COLOURS, low_contrast

CONTROLS = (
    "[...document.querySelectorAll('a, button, input, textarea, summary, [tabindex=\"0\"]')]"
    ".filter(e => e.checkVisibility({ visibilityProperty: true })"
    " && !(e.type === 'radio' && !e.checked))"
)


def everything(fake: RequestConsole) -> None:
    """Requests that show as much as they can: 42 waits, 43 failed, 44 is confirmed, 45 is one
    that the page does not know."""
    asked, row = ask_draft(fake, steps=SET_UP)
    five = [user(f"wiki-{n}", current=None, addresses=[]) for n in range(5)]
    use = {"name": "wiki_token", "use": "new", "used_by": five, "more": 2}
    first = row.review()["addresses"][0]
    addresses = [first, {**first, **origin("files.example.org"), "use": "link"}]
    reviewed(row, addresses=addresses, credentials=[use])
    row.name = "a-name-that-is-long-" * 9
    row.schedule = "9 * * * *"  # so `why_not` is there
    asked.digest = "0" * 64
    failed = fake.ask("team-share", steps=[TEST]).moved("failed", failed_code="test_failed")
    failed.result = result(("test", "failed", "test_failed"))
    fake.ask("issue-tracker", asker_off=True).moved("running")
    fake.outside = True
    for number, state in enumerate(["expired", "lost", "done", "waiting", "paused"], start=45):
        odd = fake.ask("eng-wiki", steps=[ENABLE, {"action": "levitate"}], number=number)
        odd.shown = {"state": state}


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_contrast_and_width(
    dark: bool, reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    everything(fake)
    page.media(dark=dark, reduced=True)
    for view in ("list", 42, 43, 44, 45, 46, 48):
        page.size(1280, 900)
        if view == "list":
            reader.requests_list("All")
            fake.ask(steps=[ENABLE])
        else:
            assert isinstance(view, int)
            reader.request(view)
            fake.asked[view - 42].shown |= {"asked_at": "2026-12-22T14:00:01Z"}
        reader.refresh()
        assert reader.notice() == ("1 new request" if view == "list" else CHANGED)
        assert len(page.js(COLOURS)) > 3
        assert low_contrast(page) == [], view
        for width in (360, 768, 1280):
            page.size(width, 900)
            assert page.js(
                "(e => e.scrollWidth === e.clientWidth && e.clientWidth <= $0)"
                "(document.documentElement)",
                width,
            ), (view, width)
            small = page.js(f"{CONTROLS}.filter(e => !e.matches('.tabs input, .client-text')"
                            " && e.offsetHeight < 44).map(e => e.outerHTML)")  # fmt: skip
            assert small == [], (view, width)


def tab_through(page: Page) -> list[str]:
    """Tab from the heading to the end: what has the focus, each with a ring."""
    page.js("(() => { document.activeElement.blur(); window.scrollTo(0, 0); })()")
    expected = page.js(f"{CONTROLS}.map((e, i) => {{ e.dataset.place = i; return i; }})")
    seen: list[Any] = []
    for _ in range(len(expected) + 1):
        page.key("Tab")
        if page.js("document.activeElement === document.body"):
            continue
        place, ring, text = page.js(
            "(e => { const s = getComputedStyle(e.type === 'radio' ? e.parentElement : e);"
            " return [Number(e.dataset.place), s.outlineStyle !== 'none'"
            " && parseFloat(s.outlineWidth) >= 2, e.textContent.slice(0, 40)]; })"
            "(document.activeElement)"
        )
        assert ring, text
        seen.append((place, text))
    assert sorted(place for place, _ in seen) == expected
    return [text for _, text in sorted(seen)]


def test_the_keyboard_alone(reader: Reader, page: Page, fake: RequestConsole) -> None:
    for _ in range(3):
        fake.ask()
    fake.row("issue-tracker").settings |= {"spaces": [f"K{n}" for n in range(100)]}
    for asked in fake.asked:
        asked.digest = fake.row("issue-tracker").digest
    reader.requests_list()
    assert [each[:10] for each in tab_through(page)][-3:] == [
        "Request 44",
        "Request 43",
        "Request 42",
    ]
    page.focus(".request-row[href='#/requests/43']")
    page.key("Enter")
    page.wait("document.title === 'Request 43 · The Brain'")
    reader.settled()
    seen = tab_through(page)
    # The settings, the link to the source, then what a person enters and decides.
    assert seen[-5].startswith("{")
    assert seen[-4:] == ["Open the source", "", "Store", "Reject request 43"]
    # The settings to their end by the keyboard.
    page.focus(".settings-text")
    page.key("End")
    page.wait(
        "(e => e.scrollTop > 0 && e.scrollTop + e.clientHeight >= e.scrollHeight - 1)"
        "(document.querySelector('.settings-text'))"
    )
    # The focus stays through a refresh, also when the view becomes outdated.
    fake.asked[1].asked_at = "2026-12-22T14:00:01Z"
    reader.refresh()
    assert reader.notice() == CHANGED
    assert page.js("document.activeElement.matches('.settings-text')")
    page.focus("button", SHOW_NOW)
    page.key("Enter")
    page.wait("document.querySelector($0).textContent === ''", NOTICE)
    assert page.js("document.activeElement.tagName") == "H1"


def test_what_a_screen_reader_has(reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.ask()
    reader.requests_list()
    rows = [node for node in page.tree() if node["role"] == "link" and "Request " in node["name"]]
    assert [node["name"] for node in rows] == ["Request 42"]
    for words in ("Switch on", "issue-tracker", "operator-mcp", "Waiting", "until 2026-12-23"):
        assert words in rows[0]["description"]
    reader.request(42)
    regions = [node["name"] for node in page.tree() if node["role"] == "region"]
    assert regions == ["All settings, 4 lines"]
    headings = [node["name"] for node in page.tree() if node["role"] == "heading"]
    actions = ["Enter credentials", "Approve credentials", "Test the connection", "Switch on"]
    last = ["Enter the credentials", "Your decision"]
    assert sorted(headings) == sorted(["Request 42", *WHOLE, *actions, *last])


SPOKEN = """
(() => { window.spoken = []; const place = document.querySelector($0);
  new MutationObserver(() => window.spoken.push(place.textContent))
    .observe(place, { childList: true, characterData: true, subtree: true });
  return place.getAttribute('role'); })()
"""


def test_the_lines_are_announced_once(reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.ask()
    reader.requests_list()
    assert page.js(SPOKEN, NOTICE) == "status"
    fake.ask()
    for _ in range(3):
        reader.refresh()
    assert page.js("window.spoken") == ["1 new request"]
    reader.request(42)
    assert page.js(SPOKEN, NOTICE) == "status"
    fake.asked[0].asked_at = "2026-12-22T14:00:01Z"
    for _ in range(3):
        reader.refresh()
    assert page.js("window.spoken") == [CHANGED]
