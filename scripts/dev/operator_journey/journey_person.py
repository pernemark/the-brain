"""The person of the journey: Chrome on the real page of the console (``docs/work/M13-24.md``
decision 3). Nothing a person decides goes through ``/api`` with the operator's token."""

from __future__ import annotations

import time
from typing import cast

from console_page_record import RecordingPage
from tests.console.chrome import Browser
from tests.console.decide_page.decider import CONFIRM, FIELDS, HOLD, LINE, REJECT, Decider
from tests.console.fake_requests import RequestConsole
from tests.console.stub import Stub

CONSOLE = "http://127.0.0.1:8081"


class Person:
    def __init__(self, browser: Browser, token: str) -> None:
        self.token = token
        self.page = RecordingPage(browser, CONSOLE)
        self.decider = Decider(self.page, cast(Stub, None), RequestConsole())
        self.signed_in = False

    def open(self, number: int) -> None:
        """The view of a request, loaded as it is now."""
        if not self.signed_in:
            self.page.open()
            self.decider.sign_in(self.token)
            self.signed_in = True
        else:
            # A view that is left before it has read its answers leaves their bodies unread.
            self.page.harvest()
        target = f"#/requests/{number}"
        if self.page.js("location.hash") == target:
            self.decider.go("#/")
        self.decider.go(target)
        self.page.wait("Boolean(document.querySelector('.request-decision'))")
        self.page.quiet()

    def shows(self) -> str:
        return str(self.page.visible_text())

    def store(self, value: str) -> None:
        self.page.wait("Boolean(document.querySelector($0))", FIELDS)
        self.decider.type(value)
        self.decider.store()

    def says(self) -> str:
        """What the page says of the last act, once it says something."""
        self.page.wait("document.querySelector($0)?.textContent", LINE)
        self.page.quiet()
        return str(self.page.text(LINE))

    def usable(self, selector: str) -> None:
        """Nothing can be pressed for a second after a view is filled."""
        self.page.wait(
            "(e => !!e && e.getAttribute('aria-disabled') !== 'true')(document.querySelector($0))",
            selector,
        )
        self.page.quiet()

    def confirm(self, number: int) -> None:
        self.usable(CONFIRM)
        if self.page.js("Boolean(document.querySelector($0))", HOLD):
            x, y = self.page.point(HOLD)
            self.page.mouse("mouseMoved", x, y)
            self.page.mouse("mousePressed", x, y)
            time.sleep(1.6)
            self.page.mouse("mouseReleased", x, y)
        else:
            self.decider.confirm(number)

    def reject(self, number: int) -> None:
        self.open(number)
        self.usable(REJECT)
        self.decider.reject(number)
        self.page.wait_text(f"Request {number} is rejected.", limit=30)
