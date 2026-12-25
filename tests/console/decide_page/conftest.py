"""A request that a person decides, in Chrome against a stub that keeps requests, sources and
credentials. After each test every answer of the stub, and everything that the page sent about a
request, kept to the contract."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.console.decide_page.decider import Decider
from tests.console.fake_requests import RequestConsole
from tests.console.page import Page
from tests.console.stub import Stub


@pytest.fixture
def fake() -> RequestConsole:
    return RequestConsole()


@pytest.fixture
def stub(fake: RequestConsole) -> Iterator[Stub]:
    server = Stub(fake)
    try:
        yield server
    finally:
        server.close()
    assert fake.wrong == []


@pytest.fixture
def person(page: Page, stub: Stub, fake: RequestConsole) -> Decider:
    """Somebody signed in, at the list of sources, with the page's clock in the test's hands."""
    someone = Decider(page, stub, fake)
    someone.sign_in()
    page.js(CLOCK)
    return someone


# The second in which nothing can be pressed, and the 1.4 seconds of a hold, pass when the test says
# so (`window.pass`), however fast the machine is.
CLOCK = """
(() => { const [set, clear] = [window.setTimeout, window.clearTimeout];
  const waiting = new Map(); let now = 0, last = 1e6;
  window.setTimeout = (run, ms, ...rest) => {
    if (ms !== 1000 && ms !== 1400) return set(run, ms, ...rest);
    last += 1; waiting.set(last, { at: now + ms, run }); return last; };
  window.clearTimeout = (id) => { if (!waiting.delete(id)) clear(id); };
  window.pass = (ms) => { now += ms;
    for (const [id, { at, run }] of [...waiting]) {
      if (at <= now && waiting.delete(id)) run(); } }; })()
"""
