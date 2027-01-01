"""One source: its state, runs and actions, and the hold to remove (criteria 7 and 8)."""

from __future__ import annotations

import time

import pytest

from tests.console.contract_check import FAILURES
from tests.console.fake import FAILED, PASSED, FakeConsole, run
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Answer, Stub, refusal

GREEN, RED = "rgb(15, 92, 44)", "rgb(179, 55, 47)"
HOLD = ".hold"
DELETE = "DELETE api/sources/{id}"


def rows_of(page: Page) -> list[list[str]]:
    return list(
        page.js(
            "[...document.querySelectorAll('tbody tr')].map(r => [...r.children]"
            ".map(c => c.textContent))"
        )
    )


def test_every_text_and_column(operator: Operator, page: Page, fake: FakeConsole) -> None:
    row = fake.row("team-share")
    row.runs = [
        run("incremental", "running", "2026-12-22T14:38:00Z", None),
        run(status="failed", finished="2026-12-22T14:30:02Z", error="PermissionError"),
        run("reconcile", started="2026-12-22T02:00:00Z", finished="2026-12-22T02:06:12Z"),
        run("backfill", started="2026-12-21T02:00:00Z", finished="2026-12-21T03:05:09Z"),
    ]
    operator.detail(row)
    assert page.texts("#band h1, #band p") == [
        "team-share",
        "File share · sync every 30 min · reconcile daily at 02:00 UTC",
    ]
    assert page.js("document.title") == "team-share · The Brain"
    assert page.texts("th") == ["Started (UTC)", "Kind", "Result", "Duration", "Error class"]
    assert rows_of(page) == [
        ["2026-12-22 14:38", "incremental", "running", "", ""],
        ["2026-12-22 14:30", "incremental", "failed", "2 s", "PermissionError"],
        ["2026-12-22 02:00", "reconcile", "succeeded", "6 min 12 s", ""],
        ["2026-12-21 02:00", "backfill", "succeeded", "1 h 5 min", ""],
    ]
    colours = page.js(
        "[...document.querySelectorAll('.result')].map(e => getComputedStyle(e).color)"
    )
    assert colours == ["rgb(11, 10, 16)", RED, GREEN, GREEN]
    assert page.text(".sync-line") == "Syncing now"
    assert page.texts(".status-text .note-line") == ["Reconciled 12 hours ago"]
    assert page.text(".status-credential") == "Credential readyLast successful sync 1 day ago"
    row.runs = row.runs[1:]
    page.tick()
    page.wait_text("Last sync failed 8 minutes ago: PermissionError")
    assert page.js("getComputedStyle(document.querySelector('.sync-line')).color") == RED
    row.runs = []
    row.schedule = row.reconcile_schedule = None
    page.tick()
    page.wait_text("No runs yet.")
    assert not page.exists("table")
    assert page.text(".band-line") == "File share · sync: no schedule · reconcile: no schedule"
    assert page.text(".sync-line") == "Never synced"
    assert "No successful sync yet" in page.visible_text()


def test_a_source_that_needs_its_credential(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    operator.detail(fake.row("eng-wiki"))
    assert page.js("document.querySelector('.switch').disabled")
    assert page.js(
        "document.getElementById(document.querySelector('.switch')"
        ".getAttribute('aria-describedby')).textContent"
    ) == ("Settings changed: approve again")
    assert page.js(
        "[...document.querySelectorAll('button')].find(e => e.textContent === 'Sync now').disabled"
    )


def test_sync_now(operator: Operator, page: Page, stub: Stub, fake: FakeConsole) -> None:
    operator.detail(fake.row("team-share"))
    page.click("Sync now")
    page.wait_text("A sync of team-share is queued.")
    page.click("Sync queued")
    page.quiet()
    assert operator.write_lines() == ["POST api/sources/{id}/sync"]
    assert operator.writes()[0].json == {}
    page.click(None, ".switch")
    page.wait_text("team-share is off.")
    page.click(None, ".switch")
    page.wait_text("team-share is on.")
    assert page.exists("button", "Sync queued")
    page.tick()
    page.wait("[...document.querySelectorAll('button')].some(e => e.textContent === 'Sync now')")
    stub.once("POST", ".*/sync", Answer(202, {"now": fake.now, "queued": False}))
    page.click("Sync now")
    page.wait_text("A sync of team-share was already waiting.")
    assert page.exists("button", "Sync queued")
    page.tick()
    stub.once("POST", ".*/sync", refusal(409, "not_on", "This source is off."))
    page.click("Sync now")
    page.wait_text("This source is off.")
    assert page.exists("button", "Sync now")


def test_the_connection_test(operator: Operator, page: Page, stub: Stub, fake: FakeConsole) -> None:
    operator.detail(fake.row("team-share"))
    gate = stub.hold("POST", ".*/test")
    page.click("Test connection")
    gate.wait_arrived()
    page.wait_text("Testing. This can take two minutes.")
    page.click("Test connection")
    gate.release()
    page.wait_text(
        "Test passed: 12 collections found, 5 of 5 sample items readable. Nothing was stored."
    )
    assert operator.write_lines() == ["POST api/sources/{id}/test"]
    colours = page.js(
        "(s => [s.color, s.backgroundColor])(getComputedStyle(document.querySelector('.report')))"
    )
    assert colours == [GREEN, "rgb(223, 243, 230)"]
    seen = set()
    for code in (*FAILURES, "new-code", None):
        fake.report = {**FAILED, "failed_code": code}
        page.click("Test connection")
        page.wait(
            "document.querySelector('.report.is-bad') && !document.querySelector('button"
            "[aria-busy=true]')"
        )
        text = page.text(".report")
        assert text.startswith("Test failed. ")
        assert code != "new-code" or text == "Test failed. new-code"
        seen.add(text)
    assert len(seen) == len(FAILURES) + 2
    fake.report = {**PASSED, "collections": 1, "sampled": 1, "outcomes": {"unknown": 1}}
    page.click("Test connection")
    page.wait_text("Test passed: 1 collection found, 0 of 1 sample item readable.")
    stub.once("POST", ".*/test", Answer(500, b"<h1>oops</h1>"))
    page.click("Test connection")
    page.wait_text("The server had an error.")
    assert page.text(".report") == ""


@pytest.mark.parametrize(
    ("code", "setting", "sentence"),
    [
        (
            "settings-refused",
            "base_url",
            "The connector refuses the settings of this source: look at base_url.",
        ),
        ("settings-refused", None, "The connector refuses the settings of this source."),
        ("root-refused", None, "This deployment does not allow this folder: BRAIN_LOCAL_ROOTS."),
        (  # a name with markup, which only a stub gives, is text
            "settings-refused",
            "<img src=x onerror=alert(1)>",
            "The connector refuses the settings of this source: look at "
            "<img src=x onerror=alert(1)>.",
        ),
        (
            "connector-error",
            "base_url",
            "The connector could not read the source. Check the settings and the credential.",
        ),
    ],
)
def test_refused_settings(
    operator: Operator,
    page: Page,
    fake: FakeConsole,
    code: str,
    setting: str | None,
    sentence: str,
) -> None:
    operator.detail(fake.row("team-share"))
    fake.report = {**FAILED, "failed_code": code, "failed_setting": setting}
    page.click("Test connection")
    page.wait("document.querySelector('.report.is-bad')")
    assert page.text(".report") == f"Test failed. {sentence}"
    assert page.js("document.querySelector('.report img')") is None


def test_a_removed_source(operator: Operator, page: Page, fake: FakeConsole) -> None:
    row = fake.row("team-share")
    row.state, row.removed_at = "removed", "2026-12-20T14:39:00Z"
    operator.detail(row)
    page.wait_text("Removed 2 days ago")
    assert len(rows_of(page)) == 4
    assert not page.exists("main button, main input, main a")
    row.credentials_left = True
    page.tick()
    page.wait_text("A stored credential could not be deleted.")
    assert page.texts("main button") == ["Delete it again"]
    page.click("Delete it again")
    page.wait("document.querySelector('.toast.is-failure')")
    page.wait("!document.querySelector('[aria-busy=true]')")
    row.credentials_left = False
    page.click("Delete it again")
    page.wait_text("The stored credential of team-share is deleted.")
    assert operator.write_lines() == [DELETE, DELETE]
    assert not page.exists("main button")


def test_a_refresh_keeps_the_focus(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    operator.detail(fake.row("team-share"))
    page.focus("button", "Test connection")
    page.js("(() => { document.activeElement.mark = 1; })()")
    fake.now = "2026-12-22T14:50:00Z"
    page.tick()
    page.wait_text("Last sync failed 19 minutes ago")
    assert page.js("document.activeElement.mark") == 1
    # Not during a hold, which never ends by itself here, however slow the machine is.
    page.js(
        "(() => { const real = window.setTimeout; window.setTimeout = (run, ms, ...rest) =>"
        " (ms === 1400 ? -1 : real(run, ms, ...rest)); })()"
    )
    x, y = page.point(HOLD)
    page.mouse("mouseMoved", x, y)
    page.mouse("mousePressed", x, y)
    stub.forget()
    page.tick()
    page.mouse("mouseReleased", x, y)
    page.quiet()
    assert stub.lines() == []
    page.tick()
    page.quiet()
    assert len(stub.lines()) == 1


# The hold. The times are real: a hold is 1.4 seconds.


@pytest.mark.parametrize("how", ["pointer", " ", "Enter"])
def test_a_full_hold_removes_once(
    how: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    operator.detail(fake.row("team-share"))
    if how == "pointer":
        x, y = page.point(HOLD)
        page.mouse("mouseMoved", x, y)
        page.mouse("mousePressed", x, y)
    else:
        page.focus(HOLD)
        page.key(how, up=False)
        for _ in range(3):
            page.key(how, up=False, repeat=True)
    start = time.monotonic()
    page.wait("document.querySelector('.hold.is-holding')")
    page.wait("location.hash === '#/'")
    assert time.monotonic() - start > 1.2
    page.wait_text("team-share is removed. Its content is hidden now.")
    if how == "pointer":
        page.mouse("mouseReleased", x, y)
    else:
        page.key(how, down=False)
    operator.settled()
    assert operator.write_lines() == [DELETE]
    assert "team-share" not in page.texts(".source-name")
    assert page.text("summary") == "Removed (1)"


EARLY = {
    "release": ("new PointerEvent('pointerdown')", "new PointerEvent('pointerup')"),
    "leave": ("new PointerEvent('pointerdown')", "new PointerEvent('pointerleave')"),
    "cancel": ("new PointerEvent('pointerdown')", "new PointerEvent('pointercancel')"),
    "blur": ("new PointerEvent('pointerdown')", "new FocusEvent('blur')"),
    "space": (
        "new KeyboardEvent('keydown', { key: ' ' })",
        "new KeyboardEvent('keyup', { key: ' ' })",
    ),
    "enter": (
        "new KeyboardEvent('keydown', { key: 'Enter' })",
        "new KeyboardEvent('keyup', { key: 'Enter' })",
    ),
}


@pytest.mark.parametrize("how", list(EARLY))
def test_a_hold_that_ends_after_one_second_removes_nothing(
    how: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    """Start and end run on the page's own clock, so a slow machine does not change their order.
    Then a second hold of a second: two short holds are not one long one."""
    operator.detail(fake.row("team-share"))
    start, end = EARLY[how]
    held = page.js(
        f"""(async () => {{
          const hold = document.querySelector(".hold");
          const wait = (ms) => new Promise((done) => setTimeout(done, ms));
          const seen = [];
          for (let i = 0; i < 2; i += 1) {{
            hold.dispatchEvent({start});
            seen.push(hold.classList.contains("is-holding"));
            await wait(1000);
            hold.dispatchEvent({end});
            seen.push(hold.classList.contains("is-holding"));
          }}
          await wait(600);
          return seen;
        }})()"""
    )
    assert held == [True, False, True, False]
    page.quiet()
    assert operator.writes() == []
    assert not page.exists("dialog")


@pytest.mark.parametrize("how", ["release", "leave", "blur", "key"])
def test_a_real_press_that_ends_at_once_removes_nothing(
    how: str, operator: Operator, page: Page, fake: FakeConsole
) -> None:
    operator.detail(fake.row("team-share"))
    x, y = page.point(HOLD)
    if how == "key":
        page.focus(HOLD)
        page.key(" ")
    else:
        page.mouse("mouseMoved", x, y)
        page.mouse("mousePressed", x, y)
        if how == "leave":
            page.mouse("mouseMoved", 5, 5)
        elif how == "blur":
            page.js("document.activeElement.blur()")
        page.mouse("mouseReleased", *((5, 5) if how == "leave" else (x, y)))
    assert not page.js("document.querySelector('.hold').classList.contains('is-holding')")
    page.quiet()
    assert operator.writes() == []
    assert not page.exists("dialog")


def test_a_click_that_cannot_be_held_asks_in_words(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    operator.detail(fake.row("team-share"))
    for close in ("Cancel", "Escape"):
        page.js("document.querySelector('.hold').click()")
        page.wait("document.querySelector('dialog')?.open")
        assert page.text("dialog h2") == "Remove team-share?"
        assert page.js("document.activeElement.textContent") == "Cancel"
        stub.forget()
        page.tick()
        if close == "Cancel":
            page.click("Cancel")
        else:
            page.key("Escape")
        page.wait("!document.querySelector('dialog')")
        page.quiet()
        assert stub.lines() == []
    page.js("document.querySelector('.hold').click()")
    page.click("Remove team-share", "button")
    page.wait_text("team-share is removed.")
    assert operator.write_lines() == [DELETE]


def test_a_removal_that_fails_or_leaves_a_credential(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    row = fake.row("team-share")
    operator.detail(row)
    stub.once("DELETE", ".*", Answer(503, {}))
    page.js("document.querySelector('.hold').click()")
    page.click("Remove team-share", "button")
    page.wait_text("The service is not ready.")
    assert page.exists(HOLD, "Hold to remove")
    row.credentials_left = True
    page.js("document.querySelector('.hold').click()")
    page.click("Remove team-share", "button")
    page.wait_text("A stored credential could not be deleted.")
    assert page.js("location.hash") == f"#/sources/{row.id}"
    assert page.exists("button", "Delete it again")
