"""The driver itself: nothing stays behind, and no name but ``127.0.0.1`` is found."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.console.chrome import Browser, ChromeError, chrome_path
from tests.console.page import Page
from tests.console.stub import Stub


def running_in(group: int) -> list[int]:
    """The processes of this group that still run (a dead one may wait for its parent)."""
    found = []
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            state, _, its_group = path.read_text().rpartition(")")[2].split()[:3]
        except OSError:
            continue
        if its_group == str(group) and state != "Z":
            found.append(int(path.parent.name))
    return found


def test_the_process_and_the_profile_are_gone_after_close() -> None:
    browser = Browser(chrome_path())
    assert browser.version
    assert os.listdir(browser.profile)
    assert running_in(browser.process.pid) != []
    browser.close()
    assert browser.process.returncode is not None
    assert not os.path.exists(browser.profile)
    assert running_in(browser.process.pid) == []


def test_no_other_host_is_reached(page: Page, stub: Stub) -> None:
    """A page without the policy of the console: only the browser's own rule stops it."""
    page.call("Page.navigate", {"url": "about:blank"})
    page.wait("location.href === 'about:blank'")
    assert page.js("fetch('http://example.org/').then(() => 'reached', () => 'failed')") == "failed"
    page.foreign.clear()  # the request itself is what the fixture would report
    assert stub.requests == []


def test_a_refused_command_is_an_error(page: Page) -> None:
    with pytest.raises(ChromeError, match="Nothing"):
        page.call("Nothing.here")


@pytest.mark.parametrize("ci", [True, False])
def test_without_chrome(ci: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_TEST_CHROME", "/nonexistent/chrome")
    monkeypatch.setenv("CI", "true" if ci else "")
    with pytest.raises(pytest.fail.Exception if ci else pytest.skip.Exception, match="no Chrome"):
        chrome_path()
