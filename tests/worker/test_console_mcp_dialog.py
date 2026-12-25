"""What a client added over MCP, switched on by a person in the page (``docs/work/M13-17.md``
criterion 1, the first amendment): the real process, its database and Chrome. This is what the
operator MCP server's writes wait for: a page that shows settings that nobody has confirmed before
it uses them. Skipped without Chrome locally, failed in CI. Synthetic data only."""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

from tests.console.chrome import Browser, chrome_path
from tests.console.fake import FakeConsole
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Stub
from tests.mcp.support import MODERN, message, protocol_headers
from tests.worker.console_process import ConsoleProcess, Site

DIALOG = "dialog.review-dialog"
ADDRESS = "https://wiki.example.org:443"


@pytest.fixture
def chrome() -> Iterator[Browser]:
    found = Browser(chrome_path())
    try:
        yield found
    finally:
        found.close()


def test_the_page_shows_what_a_client_added_before_it_is_switched_on(
    chrome: Browser, own_database_url: str, tmp_path: Path
) -> None:
    site = Site(own_database_url, tmp_path)
    site.fields["operator_identities"] = '["operator", "operator-mcp"]'
    site.identity()
    site.identity("operator-mcp")
    token = "canary-mcp-token-" + secrets.token_hex(24)
    site.write_token(token, "operator_mcp_token")

    def row() -> tuple[object, ...]:
        (found,) = site.sql("SELECT enabled, unconfirmed FROM sources")
        return found

    process = ConsoleProcess(site, kind="confluence")  # a type whose settings the page can show
    try:
        process.listening()
        call = {
            "name": "add_source",
            "arguments": {
                "name": "drafted",
                "connector_type": "confluence",
                "settings": {"base_url": "https://wiki.example.org", "spaces": [{"key": "ENG"}]},
            },
        }
        headers = {
            **dict(protocol_headers("tools/call", "add_source", MODERN)),
            "Authorization": f"Bearer {token}",
        }
        answer = process.send("POST", "/mcp", message("tools/call", call), headers=headers)
        (content,) = answer.json()["result"]["content"]
        assert json.loads(content["text"])["source"]["unconfirmed"] is True, content
        assert row() == (False, True)

        page = Page(chrome, f"http://127.0.0.1:{site.port}")
        try:
            page.open()
            # Only `sign_in` reads the stub, and only without a token.
            someone = Operator(page, cast(Stub, None), FakeConsole())
            someone.sign_in(site.token)
            someone.flip("drafted")
            page.wait("document.querySelector($0)?.open", DIALOG)
            assert ADDRESS in page.text(DIALOG)
            page.click("Cancel", f"{DIALOG} button")
            page.wait("!document.querySelector('dialog')")
            someone.idle()
            assert row() == (False, True)

            someone.flip("drafted")
            page.wait("document.querySelector($0)?.open", DIALOG)
            page.click(None, f"{DIALOG} .review-actions .primary")
            page.wait_text("drafted is on.")
            assert row() == (True, False)
        finally:
            page.finish()
        process.clean()
    finally:
        process.close()
