"""A whole source is set up over MCP with one confirmation (``docs/work/M13-39.md`` criterion 1),
once with real processes: in Chrome with the page of M13-30. The rest is in ``tests/operations``.
Skipped without Chrome locally, failed in CI. Synthetic data only."""

from __future__ import annotations

from typing import cast

from tests.console.chrome import Browser
from tests.console.decide_page.decider import CONFIRM, FIELDS, Decider
from tests.console.fake_requests import RequestConsole
from tests.console.page import Page
from tests.console.stub import Stub
from tests.worker.console_process import VALUE, Site, started
from tests.worker.test_console_confirm import KIND, USABLE, chrome, drafted
from tests.worker.test_console_mcp import site, token
from tests.worker.test_console_requests import call, ended

__all__ = ["chrome", "site", "token"]

STEPS = [
    {"action": "credentials", "fields": ["token"]},
    {"action": "approve", "references": ["console:token"]},
    {"action": "test"},
    {"action": "enable"},
]


def test_a_client_asks_and_a_person_stores_and_confirms(
    site: Site, token: str, chrome: Browser
) -> None:
    address = "https://shown.example.org"
    with started(site, kind=KIND) as process:
        source = drafted(process, token, "drafted", base_url=address, token_ref="console:token")
        about = {"source": source["id"], "expected_digest": source["settings_digest"]}
        asked = call(process, token, "set_up_source", **about, steps=STEPS)["request"]
        number = asked["number"]
        assert (asked["state"], asked["needs_person"]) == ("waiting", True)
        page = Page(chrome, f"http://127.0.0.1:{site.port}")
        try:
            page.open()
            person = Decider(page, cast(Stub, None), RequestConsole())  # no stub answers here
            person.sign_in(site.token)
            person.go(f"#/requests/{number}")
            page.wait("Boolean(document.querySelector($0))", FIELDS)
            assert address in page.visible_text()
            person.type(VALUE)
            person.store()
            page.wait_text("Stored")
            page.wait(USABLE, CONFIRM)
            person.confirm(number)
            page.wait_text(f"Request {number} is confirmed.")
        finally:
            page.finish()
        done = ended(process, token, number)
        assert done["state"] == "done", done
        assert [step["outcome"] for step in done["result"]["steps"]] == ["done"] * 4
        (found,) = call(process, token, "list_sources")["sources"]
        assert found["state"] != "off"
    ((on,),) = site.sql("SELECT enabled FROM sources WHERE id = %s", source["id"])
    assert on is True
