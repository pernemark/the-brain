"""How long the page waits for each answer (``docs/work/M13-12.md`` criterion 7)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.console.fake import TOKEN_SETTINGS, FakeConsole
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Stub
from tests.console.test_form import fill

LATE = "No answer came in time."
# Time-outs of ten seconds and more run on a clock that only the test moves.
CLOCK = """
(() => { const set = window.setTimeout, clear = window.clearTimeout;
  const waiting = new Map(); let now = 0, last = 0;
  window.setTimeout = (run, ms, ...rest) => {
    if (!(ms >= 10000)) return set(run, ms, ...rest);
    last -= 1; waiting.set(last, [now + ms, run]); return last; };
  window.clearTimeout = (id) => { if (!waiting.delete(id)) clear(id); };
  window.moveClock = (seconds) => { now += seconds * 1000;
    for (const [id, [at, run]] of waiting) if (at <= now) { waiting.delete(id); run(); } };
})()
"""


@pytest.fixture
def clocked(page: Page, stub: Stub, fake: FakeConsole) -> Operator:
    page.js(CLOCK)
    operator = Operator(page, stub, fake)
    operator.sign_in()
    return operator


def _save(operator: Operator) -> None:
    fill(operator, TOKEN_SETTINGS, access_token="s3cret")
    operator.press_main()


def _update(operator: Operator) -> None:
    operator.edit(operator.fake.row("platform-repos"))
    operator.page.fill("Sync schedule", "3 3 * * *")
    operator.press_main()


def _detail(text: str) -> Callable[[Operator], None]:
    def act(operator: Operator) -> None:
        operator.detail(operator.fake.row("team-share"))
        operator.page.click(text)

    return act


def _remove(operator: Operator) -> None:
    operator.detail(operator.fake.row("team-share"))
    operator.page.js("document.querySelector('.hold').click()")
    operator.page.click("Remove team-share", "button")


ONE = "api/sources/[^/]+"
WAITS: dict[str, tuple[str, str, Callable[[Operator], None], int]] = {
    "create": ("POST", "api/sources", _save, 60),
    "update": ("PUT", ONE, _update, 60),
    "credential": ("PUT", f"{ONE}/credentials/token", _save, 60),
    "approve": ("POST", f"{ONE}/approve", _save, 60),
    "enable": ("POST", f"{ONE}/enable", lambda operator: operator.flip("off-site"), 60),
    "disable": ("POST", f"{ONE}/disable", lambda operator: operator.flip("docs-site"), 60),
    "sync": ("POST", f"{ONE}/sync", _detail("Sync now"), 60),
    "remove": ("DELETE", ONE, _remove, 60),
    "test": ("POST", f"{ONE}/test", _detail("Test connection"), 150),
}


@pytest.mark.parametrize("name", list(WAITS))
def test_the_wait_for_a_write_and_for_the_test(
    name: str, clocked: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    method, path, act, limit = WAITS[name]
    if name == "enable":
        row = fake.row("docs-site")
        row.name, row.state = "off-site", "off"
        page.tick()
        page.wait_text("off-site")
    gate = stub.hold(method, path)
    act(clocked)
    gate.wait_arrived()
    page.js("window.moveClock($0)", limit - 1)
    page.quiet()
    assert LATE not in page.visible_text()
    assert page.js("!!document.querySelector('[aria-busy=true]')") or name == "remove"
    page.js("window.moveClock(1)")
    page.wait_text(LATE)
    (text,) = clocked.toasts()
    assert text == (
        "No answer came in time. The action may still have happened: check the source's state."
    )
    gate.release()
    clocked.idle()


def test_the_wait_for_a_read(clocked: Operator, page: Page, stub: Stub, fake: FakeConsole) -> None:
    row = fake.row("team-share")
    for hash_, path in ((f"#/sources/{row.id}", ONE), ("#/", "api/sources")):
        gate = stub.hold("GET", path)
        page.js("void (location.hash = $0)", hash_)
        gate.wait_arrived()
        page.js("window.moveClock(29)")
        page.quiet()
        assert not page.exists(".load-failure")
        page.js("window.moveClock(1)")
        page.wait("document.querySelector('.load-failure')")
        assert page.text(".load-failure p").startswith(LATE)
        gate.release()
    page.click("Sign out")
    gate = stub.hold("GET", "api/sources")
    page.fill("Operator token", stub.token)
    page.click("Sign in", "button")
    gate.wait_arrived()
    page.js("window.moveClock(29)")
    page.quiet()
    assert page.texts(".field-error") == []
    page.js("window.moveClock(1)")
    page.wait_text(LATE)
    gate.release()
