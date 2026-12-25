"""What somebody does who decides a request, in the words of the end of its view."""

from __future__ import annotations

from typing import Any

from tests.console.fake_requests import SET_UP, Asked
from tests.console.request_page.reader import Reader

CONFIRM = ".request-decision .decide-actions :is(.primary, .hold)"
HOLD = ".request-decision .hold"
REJECT = ".request-decision .secondary"
WHY = ".decide-why"
FIELDS = ".request-fields .field"
LINE = ".decide .notice-text"
CARD = ".request-decision"
CHANGED = (
    "This request or its source has changed since you opened it. Go to the top of this page and "
    "choose 'Show it as it is now'."
)
MISSING = "Store the credentials first."
UNSENT = "A field holds a value that is not stored. Store it or empty the field first."
CLEARED = "What you typed was cleared."
WAITS = "No answer came. It still waits."
ERROR_WAITS = "The server had an error. It still waits."
# What is offered: `on` for what can be used now, `off` for what is there and cannot be.
OFFERED = """
(() => { const seen = (e) => e !== null && e.checkVisibility();
  const of = (selector) => { const e = document.querySelector(selector);
    return !seen(e) ? null : e.getAttribute('aria-disabled') === 'true' ? 'off' : 'on'; };
  const fields = [...document.querySelectorAll('.request-fields .field textarea')].filter(seen);
  return { reject: of($0), confirm: of($1),
    fields: fields.length === 0 ? null : fields.every(e => e.readOnly) ? 'off' : 'on',
    why: seen(document.querySelector($2)) ? document.querySelector($2).textContent : null }; })()
"""


def two(**more: Any) -> dict[str, Any]:
    """Settings with two credentials of the console."""
    return {
        "base_url": "https://issues.example.org",
        "token_ref": "console:token",
        "key_ref": "console:key",
        **more,
    }


def steps(*fields: str) -> list[dict[str, Any]]:
    """The four steps of a set-up that asks for these fields."""
    asked = [{"action": "credentials", "fields": list(fields)}] if fields else []
    names = [f"console:{field}" for field in fields] or ["console:token"]
    return [*asked, {"action": "approve", "references": names}, *SET_UP[2:]]


class Decider(Reader):
    def pass_(self, ms: int = 1000) -> None:
        """So much time goes by on the page's clock."""
        self.page.js("window.pass($0)", ms)

    def shows(self, asked: Asked | int) -> None:
        """The view of a request, loaded anew, a second ago; the requests so far are forgotten."""
        self.request(asked)
        self.pass_()
        self.stub.forget()

    def offered(self) -> dict[str, str | None]:
        found: dict[str, str | None] = self.page.js(OFFERED, REJECT, CONFIRM, WHY)
        return found

    def line(self) -> str:
        """What became of the last act."""
        return self.page.text(LINE)

    def says(self, text: str) -> None:
        """Wait until the act is over, its reading too, and it says this."""
        self.page.wait("document.querySelector($0).textContent === $1", LINE, text)
        self.page.quiet()
        assert self.line() == text

    def type(self, value: str, place: int = 1, count: int = 1) -> None:
        self.page.fill(f"Credential {place} of {count}", value)

    def typed(self) -> list[str]:
        return list(
            self.page.js(
                "[...document.querySelectorAll('.request-fields textarea')].map(e => e.value)"
            )
        )

    def store(self) -> None:
        self.page.click("Store", "button")

    def confirm(self, number: int = 42) -> None:
        self.page.click(f"Confirm request {number}", CONFIRM)

    def reject(self, number: int = 42) -> None:
        self.page.click(f"Reject request {number}", REJECT)

    def hold(self, ms: int = 1400) -> None:
        """Hold "Confirm" by the pointer for so long."""
        x, y = self.page.point(HOLD)
        self.page.mouse("mouseMoved", x, y)
        self.page.mouse("mousePressed", x, y)
        self.pass_(ms)
        self.page.mouse("mouseReleased", x, y)

    def sent(self) -> list[tuple[str, Any]]:
        """Every write since the view was opened: what it was, without its address, and its body."""
        return [
            (
                f"{each.method} {'/'.join(each.path.split('/')[3:])}",
                each.json,
            )
            for each in self.stub.writes()
        ]

    def verbs(self) -> list[str]:
        return [verb for verb, _ in self.sent()]

    def decision(self) -> str:
        """The card with the decision."""
        return self.page.text(CARD)
