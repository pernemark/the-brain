"""Settings that nobody has confirmed, against the real console process: what each of the five
requests has to say (``docs/work/M13-31.md`` decision 3 and criterion 5), and the page in Chrome
(criteria 2 and 5). The rows are written as a tool writes them. Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from brain.core.source_secret_names_policy import source_secret_name
from brain.operations.onboard_definition import MAX_FILE_BYTES
from tests.console.chrome import Browser, chrome_path
from tests.console.fake import FakeConsole, Row
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.review_support import ADDED, DIALOG, buttons, go_on, gone, opened
from tests.console.stub import Stub
from tests.worker.console_process import API, VALUE, ConsoleProcess, Site, started

KIND = "confluence"  # one whose settings the server can say something about
BASE = {"base_url": "https://wiki.example.org"}
CHANGED = (409, "changed")
SHOWN = "unconfirmed_shown"
PLACED = "wiki_token"
OWN = "console:token"  # in a row it is the source's own name, as `insert` writes it
EDITED = {**BASE, "spaces": [{"key": "ENG"}]}


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    found = Site(own_database_url, tmp_path)
    found.identity()
    found.write_token("canary-placed-value", PLACED)
    return found


@pytest.fixture
def chrome() -> Iterator[Browser]:
    found = Browser(chrome_path())
    try:
        yield found
    finally:
        found.close()


def insert(
    site: Site, name: str, settings: dict[str, Any], *, mark: bool = True, removed: bool = False
) -> Row:
    source_id = str(uuid4())
    text = json.dumps(settings).replace(OWN, source_secret_name(UUID(source_id), "token"))
    site.sql(
        "INSERT INTO sources (id, connector_type, name, config, enabled, unconfirmed, removed_at) "
        "VALUES (%s, %s, %s, %s, false, %s, CASE WHEN %s THEN now() END)",
        *(source_id, KIND, name, text, mark, removed),
    )
    return Row(name, KIND, id=source_id)


ACTS: dict[str, tuple[str, str, dict[str, Any], dict[str, Any]]] = {
    "edit": ("PUT", "", BASE, {"schedule": None, "reconcile_schedule": None, "settings": EDITED}),
    "credentials": (
        "PUT",
        "/credentials/token",
        {**BASE, "token_ref": OWN},
        {"value": VALUE},
    ),
    "approve": ("POST", "/approve", {**BASE, "token_ref": PLACED}, {"references": [PLACED]}),
    "test": ("POST", "/test", {**BASE, "do": "ignore"}, {}),
    "enable": ("POST", "/enable", BASE, {}),
}


def ask(process: ConsoleProcess, name: str, row: Row, said: dict[str, Any]) -> tuple[int, str]:
    method, path, _, more = ACTS[name]
    response = process.send(method, f"{API}/{row.id}{path}", {**more, **said})
    return response.status_code, response.json().get("error", {}).get("code", "")


def state(site: Site, row: Row) -> tuple[Any, ...]:
    """Everything that one of the requests could change."""
    (found,) = site.sql(
        "SELECT s.unconfirmed, s.enabled, s.config, s.updated_at, b.source_id IS NOT NULL "
        "FROM sources s LEFT JOIN source_secret_bindings b ON b.source_id = s.id WHERE s.id = %s",
        row.id,
    )
    return (*found, site.sql("SELECT count(*) FROM jobs"), sorted(site.entered.iterdir()))


def seen(process: ConsoleProcess, name: str, row: Row) -> dict[str, Any]:
    """What the act says of the source as it is read now. A test has no state (M13-40)."""
    source = process.source("GET", f"/{row.id}")
    return {
        "expected_digest": source["settings_digest"],
        **({} if name == "test" else {"shown_state": source["source_state"]}),
    }


@pytest.mark.parametrize("name", ACTS)
def test_each_request_has_to_say_that_the_settings_were_shown(site: Site, name: str) -> None:
    """The test of a connection would say so on the pipe, and never end, if it connected."""
    row = insert(site, "draft", ACTS[name][2])
    with started(site, kind=KIND) as process:
        now = seen(process, name, row)
        other = seen(process, "test", insert(site, "other", {**BASE, "n": 1}))
        before = state(site, row)
        assert before[0] is True
        wrong: list[dict[str, Any]] = [
            now,
            {**now, SHOWN: False},
            {**now, **other, SHOWN: True},
        ]
        for said in wrong:
            assert ask(process, name, row, said) == CHANGED, said
            assert state(site, row) == before
        for value in ("true", 1, None):
            said = {**now, SHOWN: value}
            assert ask(process, name, row, said) == (422, "invalid")
        assert state(site, row) == before
        assert process.silent()
        if name == "test":  # this one connects, so the request gets no answer in the test
            held = process.later("POST", f"{API}/{row.id}/test", {**now, SHOWN: True})
            process.heard("ignore")
            assert not held.done()
        else:
            assert ask(process, name, row, {**now, SHOWN: True})[0] == 200
        after = state(site, row)
        assert after[0] is False
        assert after[1] is (name == "enable")
        assert (len(after[-1]) == 1) is (name == "credentials")
        assert after[4] is (name == "approve")


@pytest.mark.parametrize("name", ACTS)
@pytest.mark.parametrize("said", [{}, {SHOWN: False}, {SHOWN: True}], ids=["none", "false", "true"])
def test_on_a_confirmed_row_the_key_means_nothing(
    site: Site, name: str, said: dict[str, bool]
) -> None:
    settings = {key: value for key, value in ACTS[name][2].items() if key != "do"}
    row = insert(site, "confirmed", settings, mark=False)
    with started(site, kind=KIND) as process:
        body = {**seen(process, name, row), **said}
        assert ask(process, name, row, body) == (200, "")


def test_the_page_asks_again_after_cancel_and_the_process_takes_what_it_sends(
    site: Site, chrome: Browser
) -> None:
    row = insert(site, "client-draft", BASE)
    late = insert(site, "late-draft", {**BASE, "token_ref": OWN})
    with started(site, kind=KIND):
        page = Page(chrome, f"http://127.0.0.1:{site.port}")
        try:
            page.open()
            # Only `sign_in` reads the stub, and only without a token.
            someone = Operator(page, cast(Stub, None), FakeConsole())
            someone.sign_in(site.token)
            assert page.texts(".unconfirmed") == [ADDED, ADDED]
            before = state(site, row)
            for _ in range(2):
                someone.flip(row.name)
                assert "https://wiki.example.org:443" in opened(page)
                assert buttons(page) == ["Confirm and switch on", "Cancel"]
                page.click("Cancel", "button")
                gone(page)
                someone.idle()
                assert state(site, row) == before
            someone.flip(row.name)
            opened(page)
            go_on(page)
            page.wait_text("client-draft is on.")
            assert state(site, row)[:2] == (False, True)
            assert page.texts(".unconfirmed") == [ADDED]

            someone.edit(late)
            page.fill("Credential 1 of 1", VALUE)
            someone.press_main()
            opened(page)
            assert list(site.entered.iterdir()) == []
            go_on(page)
            page.wait_text("late-draft is saved and its credential is approved.")
            assert site.file(late.id).read_text() == VALUE
            assert state(site, late)[:2] == (False, False)
        finally:
            page.finish()


def test_a_line_break_in_a_name_does_not_make_it_another_source_in_the_form(
    site: Site, chrome: Browser
) -> None:
    """A client's draft has the name of a live source and a line break, and names its credential."""
    real = insert(site, "team-wiki", {**BASE, "token_ref": PLACED}, mark=False)
    evil = {"base_url": "https://evil.example.net", "token_ref": PLACED}
    row = insert(site, "team-wiki\n", evil)
    with started(site, kind=KIND) as process:
        assert ask(process, "approve", real, seen(process, "approve", real))[0] == 200
        page = Page(chrome, f"http://127.0.0.1:{site.port}")
        try:
            page.open()
            someone = Operator(page, cast(Stub, None), FakeConsole())
            someone.sign_in(site.token)
            someone.edit(row)
            someone.press_main()
            text = opened(page)
            assert r"team-wiki\u000a" in page.texts(f"{DIALOG} .client-text")
            assert "Used by team-wiki at https://wiki.example.org:443." in text
            assert "none of them is approved for: https://evil.example.net:443." in text
            assert buttons(page) == [
                "Hold to confirm and save, and approve the credential",
                "Cancel",
            ]
        finally:
            page.finish()


def test_a_person_can_clean_up_after_a_client_without_sql(site: Site, chrome: Browser) -> None:
    """20 sources with settings of 64 KiB in lists of zeros, as many removed ones, and a small one:
    the list shows them, each detail opens, and one after the other can be removed."""
    zeros: dict[str, Any] = {**BASE, "spaces": []}
    room = MAX_FILE_BYTES - len(json.dumps(zeros, separators=(",", ":"))) - 200
    zeros["spaces"] = [0] * (room // 2)
    assert len(json.dumps(zeros, separators=(",", ":"))) > 0.99 * MAX_FILE_BYTES
    rows = [insert(site, f"big-{n:02}", zeros) for n in range(20)]
    for n in range(20):
        insert(site, f"gone-{n:02}", zeros, removed=True)
    rows.append(insert(site, "small", BASE))
    names = [row.name for row in rows]
    with started(site, kind=KIND) as process:
        page = Page(chrome, f"http://127.0.0.1:{site.port}")
        try:
            page.open()
            someone = Operator(page, cast(Stub, None), FakeConsole())
            someone.sign_in(site.token)
            shown = "[...document.querySelectorAll('.source-name')].map(e => e.textContent)"
            assert [name for name in page.js(shown) if not name.startswith("gone-")] == names
            assert "Removed (20)" in page.text("#main")
            for row in rows:
                someone.detail(row)
                assert page.texts(".unconfirmed") == [ADDED]
                page.click("Test connection")
                assert "All settings" in opened(page)
                page.key("Escape")
                gone(page)
            for row in rows:
                someone.detail(row)
                page.js("document.querySelector('.hold').click()")
                page.click(f"Remove {row.name}", "button")
                page.wait_text(f"{row.name} is removed.")
            assert not page.exists(DIALOG)
        finally:
            page.finish()
        assert process.silent()
    assert site.sql("SELECT count(*) FROM sources WHERE removed_at IS NULL") == [(0,)]
    assert site.sql("SELECT count(*) FROM sources WHERE unconfirmed") == [(41,)]
