"""Fixtures of the console page's tests: one Chrome for the session, a stub and a page per test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.console.chrome import Browser, chrome_path
from tests.console.fake import FakeConsole
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Stub


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    chrome = Browser(chrome_path())
    try:
        yield chrome
    finally:
        chrome.close()


@pytest.fixture
def fake() -> FakeConsole:
    return FakeConsole()


@pytest.fixture
def stub(fake: FakeConsole) -> Iterator[Stub]:
    server = Stub(fake)
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def page(browser: Browser, stub: Stub) -> Iterator[Page]:
    """A page at the sign-in card. The test fails on any error of the page."""
    opened = Page(browser, stub.origin)
    try:
        opened.open()
        yield opened
    finally:
        opened.finish()


@pytest.fixture
def operator(page: Page, stub: Stub, fake: FakeConsole) -> Operator:
    """Someone signed in, at the list."""
    someone = Operator(page, stub, fake)
    someone.sign_in()
    return someone
