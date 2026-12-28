"""A person decides what a client asked for (``docs/work/M13-18.md`` criteria 1 and 9), with real
processes: in Chrome with the page of M13-30, and after a kill between the confirmation and the
start. The rest is in ``tests/operations``. Skipped without Chrome locally, failed in CI. Synthetic
data only."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest

from tests.console.chrome import Browser, chrome_path
from tests.console.decide_page.decider import CONFIRM, REJECT, Decider
from tests.console.fake_requests import RequestConsole
from tests.console.page import Page
from tests.console.stub import Stub
from tests.worker.console_process import ConsoleProcess, Site, started
from tests.worker.test_console_mcp import site, token
from tests.worker.test_console_requests import asked, call, decided, ended, row

__all__ = ["site", "token"]
KIND = "confluence"  # one whose settings the page can show
USABLE = "document.querySelector($0)?.getAttribute('aria-disabled') !== 'true'"


@pytest.fixture
def chrome() -> Iterator[Browser]:
    found = Browser(chrome_path())
    try:
        yield found
    finally:
        found.close()


def drafted(process: ConsoleProcess, token: str, name: str, **settings: Any) -> dict[str, Any]:
    """A source that the client added, which no person has confirmed."""
    about = {"name": name, "connector_type": KIND, "settings": settings}
    found: dict[str, Any] = call(process, token, "add_source", **about)["source"]
    return found


def carried_out(process: ConsoleProcess) -> list[tuple[str, int]]:
    records = [each for each in process.records() if each["msg"] == "operator request"]
    return [(str(each["event"]), int(each["number"])) for each in records if "number" in each]


def test_a_person_confirms_and_rejects_on_the_page(site: Site, token: str, chrome: Browser) -> None:
    address = "https://shown.example.org"
    with started(site, kind=KIND) as process:
        source = drafted(process, token, "drafted", base_url=address)
        confirmed = asked(process, token, source)
        rejected = asked(process, token, drafted(process, token, "other", base_url=address))
        page = Page(chrome, f"http://127.0.0.1:{site.port}")
        try:
            page.open()
            person = Decider(page, cast(Stub, None), RequestConsole())  # no stub answers here
            person.sign_in(site.token)
            person.go(f"#/requests/{confirmed}")
            page.wait("Boolean(document.querySelector($0))", CONFIRM)
            assert address in page.visible_text()
            page.wait(USABLE, CONFIRM)  # a second after it was drawn
            person.confirm(confirmed)
            page.wait_text(f"Request {confirmed} is confirmed.")
            person.go(f"#/requests/{rejected}")
            page.wait("Boolean(document.querySelector($0))", REJECT)
            page.wait(USABLE, REJECT)
            person.reject(rejected)
            page.wait_text(f"Request {rejected} is rejected.")
        finally:
            page.finish()
        done = ended(process, token, confirmed)
        (step,) = done["result"]["steps"]
        assert (done["state"], step["outcome"], step["report"]["passed"]) == ("done", "done", True)
        assert decided(process, rejected, "confirm").json()["error"]["code"] == "already_decided"
        assert call(process, token, "get_request", number=rejected)["request"]["state"] == (
            "rejected"
        )
        assert row(site, rejected) == ("rejected", None)
        assert [each for each in carried_out(process) if each[1] == rejected] == [
            ("asked", rejected),
            ("rejected", rejected),
        ]


def test_a_process_killed_after_the_confirmation_leaves_it_to_the_next(
    site: Site, token: str
) -> None:
    with started(site, "no-request", kind=KIND) as process:
        process.heard("take")
        number = asked(process, token, drafted(process, token, "drafted"))
        assert decided(process, number, "confirm").status_code == 202
        assert row(site, number) == ("queued", None)
    with started(site, kind=KIND) as process:
        assert ended(process, token, number)["state"] == "done"
        events = [event for event, _ in carried_out(process)]
        assert events == ["started", "step", "ended"]
    with started(site, kind=KIND) as process:
        assert call(process, token, "get_request", number=number)["request"]["state"] == "done"
        assert decided(process, number, "confirm").json()["error"]["code"] == "already_decided"
        assert carried_out(process) == []
