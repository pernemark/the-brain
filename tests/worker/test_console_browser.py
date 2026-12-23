"""The console page in Chrome, served by the real process (``docs/work/M13-7.md`` criterion 3):
sign in with the token of a real file, save and approve with a credential, test, switch on, sync,
switch off and remove. The rows and the credential file are checked after each step, and the page
fails the test for a policy violation, an error or a request elsewhere (``tests/console/page.py``).
Skipped without Chrome locally, failed in CI. Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

from tests.console.chrome import Browser, chrome_path
from tests.console.fake import FakeConsole
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Stub
from tests.worker.console_process import ENTERED, VALUE, Site, started


@pytest.fixture
def chrome() -> Iterator[Browser]:
    found = Browser(chrome_path())
    try:
        yield found
    finally:
        found.close()


def test_the_page_works_against_the_real_process(
    chrome: Browser, own_database_url: str, tmp_path: Path
) -> None:
    site = Site(own_database_url, tmp_path)
    site.identity()

    def row() -> tuple[object, ...]:
        (found,) = site.sql(
            "SELECT s.enabled, s.removed_at IS NOT NULL, b.secret_names FROM sources s "
            "LEFT JOIN source_secret_bindings b ON b.source_id = s.id"
        )
        return found

    with started(site) as process:
        page = Page(chrome, f"http://127.0.0.1:{site.port}")
        try:
            page.open()
            # Only `sign_in` reads the stub, and only without a token.
            someone = Operator(page, cast(Stub, None), FakeConsole())
            someone.sign_in(site.token)
            someone.add()
            page.fill("Name", "canary-wiki")
            page.fill("Settings", json.dumps(ENTERED))
            page.fill("Access token", VALUE)
            someone.press_main()
            page.wait_text("canary-wiki is saved and its credential is approved.")
            ((source_id,),) = site.sql("SELECT id::text FROM sources")
            stored = site.file(source_id)
            assert stored.read_text() == VALUE
            assert row() == (False, False, [stored.name])

            someone.idle()
            someone.press_main()
            page.wait_text("Test passed: ")
            assert row()[0] is False
            someone.idle()
            someone.press_main()
            page.wait_text("canary-wiki is on.")
            assert row() == (True, False, [stored.name])

            someone.go(f"#/sources/{source_id}")
            page.click("Sync now")
            page.wait_text("A sync of canary-wiki is queued.")
            assert site.sql("SELECT kind, state, payload FROM jobs") == [
                ("sync", "queued", {"source_id": source_id})
            ]
            page.click(None, ".switch")
            page.wait_text("canary-wiki is off.")
            assert row() == (False, False, [stored.name])
            assert stored.exists()

            someone.idle()
            page.js("document.querySelector('.hold').click()")
            page.click("Remove canary-wiki", "button")
            page.wait_text("canary-wiki is removed.")
            assert row() == (False, True, None)
            assert list(site.entered.iterdir()) == []
        finally:
            page.finish()
        process.stop(15)
        assert process.ended()[0] == 0
