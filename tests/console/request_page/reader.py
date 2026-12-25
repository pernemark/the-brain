"""What somebody does who looks at requests, in the words of their two views."""

from __future__ import annotations

from tests.console.fake_requests import Asked, RequestConsole
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Stub

ENTRY = "#band a[href='#/requests']:not(.back)"
NOTICE = ".notice-text"
SHOW_NOW = "Show it as it is now"
CHANGED = "This request or its source has changed since you opened it."
# What the page does every five seconds is done by the test, as the page's other timers.
CAUGHT_TIMERS = """
(() => { const [set, clear] = [window.setInterval, window.clearInterval];
  window.follows = new Map(); let last = 1e6;
  window.setInterval = (run, ms, ...rest) => { if (ms !== 5000) return set(run, ms, ...rest);
    last += 1; window.follows.set(last, run); return last; };
  window.clearInterval = (id) => { if (!window.follows.delete(id)) clear(id); }; })()
"""
# How many answers the page waits for, from the first call on.
COUNTED_FETCHES = """
(() => { if (window.fetching === undefined) { const send = window.fetch; window.fetching = 0;
  window.fetch = (...all) => { window.fetching += 1;
    return send(...all).finally(() => { window.fetching -= 1; }); }; }
  return window.fetching; })()
"""


class Reader(Operator):
    def __init__(self, page: Page, stub: Stub, fake: RequestConsole) -> None:
        super().__init__(page, stub, fake)
        self.requests = fake

    def catch_timers(self) -> None:
        self.page.js(CAUGHT_TIMERS)

    def five_seconds(self) -> int:
        """The time of the five-second reading comes. Gives how many timers there are."""
        return int(self.page.js("[...window.follows.values()].map(run => run()).length"))

    def requests_list(self, tab: str = "Waiting") -> None:
        """The list, loaded anew, with this filter."""
        self.sources_again()
        self.go("#/requests")
        if tab != "Waiting":
            self.page.click(tab, "label")
            self.page.quiet()
            self.settled()

    def request(self, asked: Asked | int) -> str:
        """The view of a request, loaded anew. Gives its text."""
        self.sources_again()
        number = asked if isinstance(asked, int) else asked.number
        self.go(f"#/requests/{number}")
        return self.page.text(".content")

    def entry(self) -> str | None:
        """The entry of the band, or None when it is not there."""
        found = self.page.texts(ENTRY)
        assert len(found) < 2
        return found[0] if found else None

    def notice(self) -> str:
        return self.page.text(NOTICE)

    def section(self, title: str) -> str:
        """The text of a part, without its title."""
        return str(
            self.page.js(
                "(() => { const e = [...document.querySelectorAll('.content section')]"
                ".find(e => e.querySelector('h2')?.textContent === $0);"
                " return e ? e.textContent.replace($0, '') : ''; })()",
                title,
            )
        )

    def titles(self) -> list[str]:
        return self.page.texts(".content h2")

    def refresh(self) -> None:
        """The thirty seconds are over, and every answer to it has reached the page, however slow
        the machine is."""
        before = self.page.js(COUNTED_FETCHES)
        self.page.tick()
        self.answered(before)

    def answered(self, held: int) -> None:
        """The page waits for no more than ``held`` answers, from the first refresh on."""
        self.page.wait("window.fetching <= $0", held)
        self.page.quiet()
