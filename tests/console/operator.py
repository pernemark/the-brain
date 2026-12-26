"""What an operator does on the page, in the words of its views."""

from __future__ import annotations

import time
from typing import Any

from tests.console.fake import FakeConsole, Row
from tests.console.page import LIMIT, Page
from tests.console.stub import Request, Stub

COUNT = "GET api/requests?state=waiting&limit=1"


class Operator:
    def __init__(self, page: Page, stub: Stub, fake: FakeConsole) -> None:
        self.page = page
        self.stub = stub
        self.fake = fake

    def sign_in(self, token: str | None = None) -> None:
        # A real server has no stub (tests/worker/test_console_browser.py).
        asked = self.stub.lines().count(COUNT) if self.stub else 0
        self.page.fill("Operator token", token or self.stub.token)
        self.page.click("Sign in", "button")
        self.page.wait(
            "!document.querySelector('.sign-in') && !document.querySelector('#app').inert"
        )
        self.settled()
        # The page asks for the number of requests once after each sign-in. It has arrived when this
        # returns, so it is in no list of requests that a test begins now.
        end = time.monotonic() + LIMIT
        while self.stub and self.stub.lines().count(COUNT) == asked:
            assert time.monotonic() < end, "the page did not ask for the number of requests"
            time.sleep(0.005)

    def settled(self) -> None:
        """Wait until the view has its content."""
        self.page.wait(
            "document.querySelector('.content, .load-failure')"
            " && !document.querySelector('.handoff[aria-busy=true], .skeleton')"
        )

    def go(self, hash_: str) -> None:
        """Another view, by its address. The view that was open is gone when this returns."""
        self.page.js("document.querySelector('#main > *').dataset.old = '1'")
        self.page.js("void (location.hash = $0)", hash_)
        self.page.wait("!document.querySelector('[data-old]')")
        self.settled()

    def detail(self, row: Row) -> None:
        self.go(f"#/sources/{row.id}")

    def edit(self, row: Row) -> None:
        self.go(f"#/sources/{row.id}/edit")

    def add(self) -> None:
        self.go("#/add")

    def sources(self) -> None:
        self.go("#/")

    def sources_again(self) -> None:
        """The list, loaded anew whatever is open."""
        self.go("#/none-such" if self.page.js("location.hash") in ("", "#/") else "#/")

    def card(self, name: str) -> dict[str, object]:
        """The parts of one card of the list."""
        found = self.page.wait(
            "(() => { const card = [...document.querySelectorAll('.source-card')]"
            ".find(e => e.querySelector('.source-name').textContent === $0);"
            " if (!card) return null;"
            " const at = (s) => card.querySelector(s); const input = at('.switch'); return {"
            " line: at('.source-title .secondary').textContent, badge: at('.badge').textContent,"
            " tone: at('.badge').className, sync: at('.sync-line').textContent,"
            " syncFailed: at('.sync-line').classList.contains('is-failed'),"
            " note: at('.note-line').textContent,"
            " noteFailed: at('.note-line').classList.contains('is-failed'),"
            " state: at('.switch-state').textContent, on: input.checked,"
            " disabled: input.disabled, busy: input.getAttribute('aria-busy') === 'true',"
            " shown: !card.hidden }; })()",
            name,
        )
        assert isinstance(found, dict)
        return found

    def flip(self, name: str) -> None:
        """Click the switch of a card."""
        self.page.js(
            "[...document.querySelectorAll('.source-card')].forEach(e =>"
            " e.classList.toggle('t-flip',"
            " e.querySelector('.source-name').textContent === $0))",
            name,
        )
        self.page.click(None, ".t-flip .switch")

    def main_button(self) -> str:
        return self.page.text("#main .actions .primary")

    def press_main(self) -> None:
        self.page.click(None, "#main .actions .primary")

    def idle(self) -> None:
        """Wait until the form or the detail waits for no answer."""
        self.page.wait("!document.querySelector('[aria-busy=true]')")

    def writes(self) -> list[Request]:
        return self.stub.writes()

    def said(self) -> list[Any]:
        """The body of each write so far. That it has ``shown_state``, or for a test, a switch-off
        and the like has none, is checked here; its value by the fake, which knows the state."""
        bodies = []
        for request in self.stub.writes():
            body = dict(request.json or {})
            place = request.line.partition(" api/sources/")[2].partition("/")[2]
            one = request.line.startswith("PUT ") or place in ("approve", "enable")
            assert (type(body.pop("shown_state", None)) is str) is one, request.line
            bodies.append(body)
        return bodies

    def write_lines(self) -> list[str]:
        """The writes so far, with ``{id}`` for a source's id."""
        lines = []
        for request in self.stub.writes():
            line = request.line
            for row in self.fake.rows:
                line = line.replace(row.id, "{id}")
            lines.append(line)
        return lines

    def toasts(self) -> list[str]:
        return self.page.texts("#toasts .toast-text")
