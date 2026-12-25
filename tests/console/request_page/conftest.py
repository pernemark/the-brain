"""The page of the requests against a stub that has them. After each test: every answer of the stub
kept to the contract, and nothing but ``GET`` was sent for a request (``docs/work/M13-19.md``
criteria 1 and 9)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.console.fake_requests import RequestConsole
from tests.console.page import Page
from tests.console.request_page.reader import Reader
from tests.console.stub import Answer, Gate, Request, Stub


class RecordingStub(Stub):
    """Keeps every write to a request, whatever a test forgets."""

    def __init__(self, fake: RequestConsole) -> None:
        self.sent: list[str] = []
        super().__init__(fake)

    def answer(self, request: Request) -> tuple[Answer, Gate | None]:
        if request.path.startswith("api/requests") and request.method != "GET":
            self.sent.append(request.line)
        return super().answer(request)


@pytest.fixture
def fake() -> RequestConsole:
    return RequestConsole()


@pytest.fixture
def stub(fake: RequestConsole) -> Iterator[Stub]:
    server = RecordingStub(fake)
    try:
        yield server
    finally:
        server.close()
    assert server.sent == []
    assert fake.wrong == []


@pytest.fixture
def reader(page: Page, stub: Stub, fake: RequestConsole) -> Reader:
    """Somebody signed in, at the list of sources. A test may put requests in before or after."""
    someone = Reader(page, stub, fake)
    someone.sign_in()
    return someone
