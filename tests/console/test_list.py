"""The list, its filter, the untrusted text in it and the switch (criteria 4, 5 and 6)."""

from __future__ import annotations

import copy
import json
import time
from typing import Any

import pytest

from tests.console.fake import TOKEN_SETTINGS, FakeConsole, Row, run
from tests.console.operator import Operator
from tests.console.page import Page
from tests.console.stub import Answer, Request, Stub, refusal

TONES = {
    "is-ok": ("rgb(223, 243, 230)", "rgb(15, 92, 44)"),
    "is-neutral": ("rgb(230, 228, 234)", "rgb(59, 57, 66)"),
    "is-warn": ("rgb(253, 236, 203)", "rgb(122, 74, 0)"),
    "is-bad": ("rgb(253, 224, 222)", "rgb(143, 36, 29)"),
}
FAILED = run(status="failed", finished="2026-12-22T14:30:02Z", error="PermissionError")
OLD = "2026-12-22T10:30:41Z"
RECONCILE_FAILED = run(
    "reconcile", "failed", "2026-12-22T11:30:00Z", "2026-12-22T11:39:00Z", "TimeoutError"
)


# credential state, badge text, tone, the second line, whether an off source can go on
CREDENTIALS = [
    ("ready", "Credential ready", "is-ok", "Not reconciled yet", True),
    ("not_needed", "No credential needed", "is-neutral", "Not reconciled yet", True),
    ("unapproved", "Needs approval", "is-warn", "Approve the credential", False),
    ("outdated", "Needs approval", "is-warn", "Settings changed: approve again", False),
    ("missing", "Credential missing", "is-bad", "Add the credential, then approve it", False),
    ("sideways", "sideways", "is-neutral", "Not reconciled yet", False),
]


def test_every_state_and_credential_state(
    operator: Operator, page: Page, fake: FakeConsole
) -> None:
    states = [("on", "On"), ("off", "Off"), ("draft", "Draft"), ("paused", "paused")]
    fake.rows = [
        Row(f"{state}-{credential}", state=state, shown={"credential_state": credential})
        for state, _ in states
        for credential, *_ in CREDENTIALS
    ]
    operator.sources_again()
    for state, label in states:
        for credential, badge, tone, note, can in CREDENTIALS:
            name = f"{state}-{credential}"
            card = operator.card(name)
            assert (card["badge"], card["tone"]) == (badge, f"badge {tone}"), name
            assert (card["state"], card["on"]) == (label, state == "on"), name
            assert (card["sync"], card["note"]) == ("Never synced", note), name
            enabled = state == "on" or (state in ("off", "draft") and can)
            assert card["disabled"] is not enabled, name
            described = page.js(
                "(() => { const card = [...document.querySelectorAll('.source-card')]"
                ".find(e => e.querySelector('.source-name').textContent === $0);"
                " const id = card.querySelector('.switch').getAttribute('aria-describedby');"
                " return id && document.getElementById(id).textContent; })()",
                name,
            )
            blocked = state != "on" and not can
            assert described == (note if blocked else None), name
    for tone, colours in TONES.items():
        shown = page.js(
            "(() => { const s = getComputedStyle(document.querySelector($0));"
            " return [s.backgroundColor, s.color]; })()",
            f".badge.{tone}",
        )
        assert tuple(shown) == colours


SYNCS: list[tuple[str, dict[str, Any], str, bool, str, bool]] = [
    ("never", {}, "Never synced", False, "Not reconciled yet", False),
    (
        "running",
        {"last_sync": run(status="running", finished=None)},
        "Syncing now",
        False,
        "Not reconciled yet",
        False,
    ),
    (
        "synced",
        {
            "last_sync": run(),
            "last_sync_success_at": "2026-12-22T14:33:00Z",
            "last_reconcile": run("reconcile"),
            "last_reconcile_success_at": "2026-12-22T02:06:12Z",
        },
        "Synced 6 minutes ago",
        False,
        "Reconciled 12 hours ago",
        False,
    ),
    (
        "one",
        {"last_sync": run(), "last_sync_success_at": "2026-12-22T14:38:00Z"},
        "Synced 1 minute ago",
        False,
        "Not reconciled yet",
        False,
    ),
    (
        "fresh",
        {"last_sync": run(), "last_sync_success_at": "2026-12-22T14:38:30.5Z"},
        "Synced less than a minute ago",
        False,
        "Not reconciled yet",
        False,
    ),
    (
        "failed",
        {"last_sync": FAILED, "last_sync_success_at": OLD},
        "Last sync failed 8 minutes ago",
        True,
        "PermissionError · last success 4 hours ago",
        False,
    ),
    (
        "failed-first",
        {"last_sync": FAILED},
        "Last sync failed 8 minutes ago",
        True,
        "PermissionError · never succeeded",
        False,
    ),
    (
        "reconcile-failed",
        {
            "last_sync": run(),
            "last_sync_success_at": "2026-12-19T14:00:00Z",
            "last_reconcile": RECONCILE_FAILED,
            "last_reconcile_success_at": "2026-12-21T02:00:00Z",
        },
        "Synced 3 days ago",
        False,
        "Last reconcile failed 3 hours ago · TimeoutError",
        True,
    ),
    (
        "odd",
        {"last_sync": run(status="paused")},
        "Last sync: paused",
        False,
        "Not reconciled yet",
        False,
    ),
]


def test_every_last_sync(operator: Operator, page: Page, fake: FakeConsole) -> None:
    """The page's clock is three hours off (``page.PRELUDE``): the times count from ``now``."""
    fake.rows = [
        Row(name, "web", state="on", shown=copy.deepcopy(shown)) for name, shown, *_ in SYNCS
    ]
    operator.sources_again()
    assert page.js("Date.now()") / 1000 - time.time() > 2.9 * 3600
    for name, _, sync, sync_failed, note, note_failed in SYNCS:
        card = operator.card(name)
        assert (card["sync"], card["syncFailed"]) == (sync, sync_failed), name
        assert (card["note"], card["noteFailed"]) == (note, note_failed), name
    page.click("Failing")
    assert page.texts(".source-name") == ["failed", "failed-first", "reconcile-failed"]


SCHEDULES = [
    ("*/30 * * * *", "every 30 min"),
    ("*/5 * * * *", "every 5 min"),
    ("0 * * * *", "every hour"),
    ("17 * * * *", "every hour"),
    ("0 2 * * *", "daily at 02:00 UTC"),
    ("5 23 * * *", "daily at 23:05 UTC"),
    (None, "no schedule"),
    ("0,30 * * * *", "cron 0,30 * * * * (UTC)"),
    ("0 2 * * 1", "cron 0 2 * * 1 (UTC)"),
    ("0-30/10 * * * *", "cron 0-30/10 * * * * (UTC)"),
    ("*/99 * * * *", "cron */99 * * * * (UTC)"),
    ("61 * * * *", "cron 61 * * * * (UTC)"),
]


def test_every_form_of_schedule(operator: Operator, page: Page, fake: FakeConsole) -> None:
    fake.rows = [
        Row(f"s{place:02}", "web", schedule=cron) for place, (cron, _) in enumerate(SCHEDULES)
    ]
    operator.sources_again()
    for place, (_, words) in enumerate(SCHEDULES):
        assert operator.card(f"s{place:02}")["line"] == f"Web · {words}"
    types = [
        ("github", "GitHub"),
        ("files", "File share"),
        ("confluence", "Confluence"),
        ("confluencecloud", "Confluence Cloud"),
        ("jira", "Jira"),
        ("jiracloud", "Jira Cloud"),
        ("other", "other"),
    ]
    fake.rows = [Row(f"t-{kind}", kind) for kind, _ in types]
    page.tick()
    for kind, label in types:
        assert operator.card(f"t-{kind}")["line"] == f"{label} · every hour"


def test_the_filters_and_the_removed(operator: Operator, page: Page, fake: FakeConsole) -> None:
    gone = Row("old-archive", "web", state="removed", removed_at="2026-12-01T10:00:00Z")
    failed_gone = Row(
        "old-failing",
        "web",
        state="removed",
        removed_at="2026-12-02T10:00:00Z",
        shown={"last_sync": FAILED},
    )
    fake.rows += [gone, failed_gone]
    operator.sources_again()
    everything = ["docs-site", "eng-wiki", "issue-tracker", "platform-repos", "team-share"]
    for name, shown in (
        ("On", ["docs-site", "platform-repos", "team-share"]),
        ("Off", ["eng-wiki", "issue-tracker"]),
        ("Failing", ["team-share"]),
        ("All", everything),
    ):
        page.click(name)
        assert page.texts(".source-name") == shown
        assert not page.exists(".nothing")
    assert page.text("summary") == "Removed (2)"
    assert not page.exists(".removed-entry")
    page.click("Removed (2)")
    assert page.texts(".removed-entry") == [
        "old-archiveRemoved 2026-12-01 10:00 UTC",
        "old-failingRemoved 2026-12-02 10:00 UTC",
    ]
    fake.rows = [row for row in fake.rows if row.name != "team-share"]
    page.click("Failing")
    page.tick()
    page.wait_text("No source matches this filter.")
    assert page.texts(".source-name") == []
    page.click("old-archive")
    page.wait("location.hash === $0", f"#/sources/{gone.id}")


def test_an_empty_list(operator: Operator, page: Page, fake: FakeConsole) -> None:
    fake.rows = []
    operator.sources_again()
    page.wait_text("No sources yet.")
    assert not page.exists(".tabs")
    page.click("Add source", "main a")
    page.wait("location.hash === '#/add'")


def test_a_refresh_changes_values_in_place(
    operator: Operator, page: Page, fake: FakeConsole, stub: Stub
) -> None:
    fake.rows.append(Row("old", "web", state="removed", removed_at="2026-12-01T10:00:00Z"))
    operator.sources_again()
    page.click("Removed (1)")
    page.click("On")
    page.focus(".source-name", "platform-repos")
    page.js("(() => { document.activeElement.mark = 1; window.scrollTo(0, 40); })()")
    before = page.js("scrollY")
    fake.now = "2026-12-22T14:49:00Z"
    fake.row("platform-repos").schedule = "*/20 * * * *"
    fake.rows.append(Row("aaa-new", "web"))
    page.tick()
    page.wait_text("Synced 16 minutes ago")
    assert operator.card("platform-repos")["line"] == "GitHub · every 20 min"
    assert page.js("document.activeElement.mark") == 1
    assert page.js("scrollY") == before
    assert page.js("document.querySelector('details').open")
    assert page.texts(".source-name")[0] == "aaa-new"
    # A failed refresh says so once and keeps the data.
    for _ in range(2):
        stub.once("GET", "api/sources", Answer(503, {}))
        page.tick()
        page.quiet()
    assert operator.toasts() == ["Could not refresh. The data shown is from 2026-12-22 14:49 UTC."]
    assert len(page.texts(".source-name")) == 4


def test_no_refresh_while_hidden_or_while_a_request_is_open(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    gate = stub.hold("POST", ".*/disable")
    operator.flip("docs-site")
    gate.wait_arrived()
    stub.forget()
    page.tick()
    page.quiet()
    assert stub.lines() == []
    gate.release()
    page.wait_text("docs-site is off.")
    page.js("Object.defineProperty(document, 'hidden', { value: true, configurable: true })")
    page.tick()
    page.quiet()
    assert stub.lines() == []
    page.js("delete document.hidden")
    # A refresh that started before a switch may carry the older state: it is not used.
    old = fake(Request("GET", "api/sources", {}, b""))
    gate = stub.hold("GET", "api/sources", old)
    page.tick()
    gate.wait_arrived()
    operator.flip("docs-site")
    page.wait_text("docs-site is on.")
    gate.release()
    page.quiet()
    assert operator.card("docs-site")["on"] is True


# The switch.


def test_the_switch(operator: Operator, page: Page, stub: Stub, fake: FakeConsole) -> None:
    gate = stub.hold("POST", ".*/disable")
    operator.flip("docs-site")
    gate.wait_arrived()
    card = operator.card("docs-site")
    assert (card["on"], card["busy"]) == (False, True)
    operator.flip("docs-site")
    page.quiet()
    assert operator.card("docs-site")["on"] is False
    gate.release()
    page.wait_text("docs-site is off. Its content is hidden now.")
    assert operator.write_lines() == ["POST api/sources/{id}/disable"]
    assert operator.writes()[0].json == {}
    assert operator.card("docs-site")["busy"] is False
    operator.flip("docs-site")
    page.wait_text(
        "docs-site is on. The next scheduled sync is in 12 minutes;"
        " one missed while it was off starts shortly."
    )
    fake.row("eng-wiki").approve().schedule = None
    fake.row("eng-wiki").approve()
    page.tick()
    page.wait("true")
    page.quiet()
    operator.flip("eng-wiki")
    told = 'eng-wiki is on. It has no sync schedule: press "Sync now" to read it.'
    page.wait_text(told)
    assert told in operator.toasts()


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (
            refusal(409, "not_ready", "Approve the credential first."),
            "Approve the credential first.",
        ),
        (Answer(503, {}), "The service is not ready. Try again in a moment."),
        (Answer(drop=True), "The connection was lost."),
    ],
    ids=["409", "503", "lost"],
)
def test_the_switch_goes_back(
    answer: Answer, text: str, operator: Operator, page: Page, stub: Stub
) -> None:
    stub.once("POST", ".*/disable", answer)
    operator.flip("docs-site")
    page.wait_text(text)
    card = operator.card("docs-site")
    assert (card["on"], card["state"], card["busy"]) == (True, "On", False)
    assert page.exists("#toasts [role=alert]")
    page.click("Dismiss")
    page.wait("document.querySelector('#toasts').childElementCount === 0")


def test_the_state_after_an_answer_is_the_servers(
    operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    source = fake.row("docs-site").detail()
    stub.once("POST", ".*/disable", Answer(200, {"now": fake.now, "source": source}))
    operator.flip("docs-site")
    page.wait_text("docs-site is on.")
    assert operator.card("docs-site")["on"] is True


# Text from the server.

HOSTILE = [
    '<img src=x onerror="window.ran=1">',
    "<script>window.ran=1</script>",
    "\" onclick='window.ran=1' x=\"",
    "\u202egnirts\u2066 desrever",
    "n" * 1000,
    "__proto__",
    "constructor",
]


@pytest.mark.parametrize(
    "text", HOSTILE, ids=["img", "script", "quotes", "bidi", "long", "proto", "constructor"]
)
def test_text_from_the_server_is_text(
    text: str, operator: Operator, page: Page, stub: Stub, fake: FakeConsole
) -> None:
    settings = {**copy.deepcopy(TOKEN_SETTINGS), "token_ref": text, "__proto__": {text: text}}
    odd = run(text, text, text, text, text)
    row = Row(
        text,
        text,
        settings,
        text,
        text,
        text,
        runs=[odd],
        shown={
            "credential_state": text,
            "last_sync": {**odd, "status": "failed"},
            "last_sync_success_at": text,
            "next_sync_at": text,
        },
    )
    gone = Row(text + "2", "web", state="removed", removed_at=text)
    fake.rows = [row, gone]

    def harmless() -> None:
        page.quiet()
        assert page.js("window.ran === undefined")
        assert not page.js("document.querySelector('main img, main script, [onclick], [onerror]')")
        assert page.js("({}).constructor === Object && Object.keys(Object.prototype).length === 0")
        assert page.js("document.documentElement.scrollWidth <= innerWidth")

    operator.sources_again()
    page.click("Removed (1)")
    assert page.texts(".source-name") == [text]
    assert page.texts(".removed-name") == [text + "2"]
    assert page.js("document.querySelector('.badge').className") == "badge is-neutral"
    assert page.js("document.querySelector('.switch').disabled")
    harmless()
    operator.detail(row)
    assert page.text("#band h1") == text
    harmless()
    operator.edit(row)
    assert json.loads(page.value("Settings")) == json.loads(json.dumps(settings))
    assert page.value("Name") == text
    harmless()
    # A refusal's text, and a report's code.
    fake.report = {**fake.report, "passed": False, "failed_code": text}
    fake.rows = [Row("plain", "web", state="on", shown={"next_sync_at": text})]
    operator.detail(fake.rows[0])
    page.click("Test connection")
    page.wait("document.querySelector('.report.is-bad')")
    stub.once("POST", ".*/sync", refusal(409, "not_on", text))
    page.click("Sync now")
    page.wait("document.querySelector('#toasts [role=alert]')")
    assert operator.toasts() == [text]
    harmless()
    # A name that reorders text cannot reorder the page's own sentence.
    fake.rows = [Row(text, "web", state="on")]
    operator.sources_again()
    page.click(None, ".switch")
    page.wait(
        "[...document.querySelectorAll('.toast-text')].some(e => e.textContent.includes('is off'))"
    )
    assert "\u202e" not in operator.toasts()[0]
    harmless()
