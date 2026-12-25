"""One request: its parts, the source, the credentials (criterion 4)."""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from tests.console import request_contract as contract
from tests.console.fake import Row
from tests.console.fake_requests import APPROVE, CREDENTIALS, ENABLE, TEST, Asked, RequestConsole
from tests.console.page import Page
from tests.console.request_page.reader import Reader
from tests.console.request_page.test_requests_list import moved
from tests.console.review_support import WIKI, draft, origin, reviewed, used, user
from tests.console.stub import Answer, Stub

EXAMPLES = Path(__file__).parents[1] / "contract_requests"
SETTINGS = ["Where the platform reads", "Who can see it", "Credentials", "All settings"]
WHOLE = ["What is asked for", *SETTINGS, "State"]
SHORT = ["What is asked for", "The source", "State"]
WAITS_ONLY = "The settings are shown only while a request waits. "
UNCONFIRMED = "No person has confirmed these settings yet."
FIRST = "No other source uses it. It would go to "
NOT_THIS = "Nobody has approved it for this source."
OWN = "Stored since 2026-12-22 13:00 UTC."


def ask_draft(fake: RequestConsole, settings: Any = None, **more: Any) -> tuple[Asked, Row]:
    row = draft(fake, settings)
    more = {"steps": [{"action": "approve", "references": ["wiki_token"]}, ENABLE], **more}
    return fake.ask(row.name, **more), row


def warned(page: Page, text: str) -> str:
    """The class of the paragraph with this text."""
    return str(page.js("[...document.querySelectorAll('.content p')].find(e =>"
                       " e.textContent.includes($0))?.className ?? 'none'", text))  # fmt: skip


@pytest.mark.parametrize("name", ["request-waiting", "request-done"])
def test_the_examples_of_the_contract(name: str, reader: Reader, page: Page, stub: Stub) -> None:
    answer = json.loads((EXAMPLES / f"{name}.json").read_text())["body"]
    number = answer["request"]["number"]
    stub.once("GET", f"api/requests/{number}", Answer(200, answer))
    text = reader.request(number)
    assert page.js("document.title") == f"Request {number} · The Brain"
    assert reader.titles() == (WHOLE if name == "request-waiting" else SHORT)
    assert "does not know" not in text
    assert not page.exists(".request-above")


def test_the_parts_in_their_order(reader: Reader, page: Page, fake: RequestConsole) -> None:
    asked = fake.ask()
    for unconfirmed in (True, False):
        asked.row.unconfirmed = unconfirmed  # type: ignore[union-attr]
        text = reader.request(asked)
        assert reader.titles() == WHOLE
        assert (UNCONFIRMED in text) is unconfirmed
    assert reader.section("Where the platform reads") == (
        "https://issues.example.org:443As written: https://issues.example.org at settings.base_url"
    )
    assert reader.section("Who can see it").startswith("Those who may see it at the source.")
    assert reader.section("Credentials") == "Credential: console:tokenTo be entered."
    assert reader.section("State").startswith(
        "Waits for a person until 2026-12-23 14:00 UTC. That is in 23 hours."
    )
    what = reader.section("What is asked for")
    assert (
        "Nameissue-trackerTypeJiraState of the sourceDraftAskedover MCP by operator-mcp at" in what
    )
    page.click("Open the source", "a")
    page.wait("location.hash.startsWith('#/sources/')")


def test_empty_parts_say_so(reader: Reader, page: Page, fake: RequestConsole) -> None:
    row = Row("open-docs", "web", {"collections": [{"id": "a", "base_url": "https://a.example.org",
              "start_urls": ["https://a.example.org/"]}]}, state="off")  # fmt: skip
    fake.rows.append(row)
    text = reader.request(fake.ask("open-docs", steps=[TEST]))
    assert reader.section("Credentials") == "The settings name no credential."
    assert "A site in this list can redirect to another public address" in text
    # The schedules are there for every request about a source.
    assert "Sync schedule0 * * * * every hourReconcile schedule0 2 * * * daily" in text
    text = reader.request(fake.ask(None, steps=[TEST]))
    assert reader.titles() == SHORT
    assert reader.section("The source") == "This request concerns no source. "
    assert not page.exists(".source-link")


def test_the_deployment_has_no_such_request(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    reader.go("#/requests/7")
    assert page.text(".load-failure p") == "There is no such request."
    assert reader.entry() is not None
    page.click("← All requests", "a")
    page.wait("document.title === 'Requests · The Brain'")
    # Only the one form of a number is the address of a request; every other shows the list.
    fake.ask()
    for number in ("0", "042", "42/", "x", "", "-1", "9007199254740993", "1" * 19, "42?a"):
        stub.forget()
        reader.sources()
        reader.go(f"#/requests/{number}")
        assert page.js("document.title") == "Requests · The Brain", number
        assert not [each for each in stub.lines() if each.startswith("GET api/requests/")]
    # An answer for another request, or with the settings of another source.
    detail = fake.asked[0].detail()
    share = fake.row("team-share").detail()
    for wrong in ({"number": 43}, {"source_detail": share}, {"source": None}, {"asker_off": None},
                  {"source_detail": {**detail["source_detail"], "name": "a "}}):  # fmt: skip
        stub.once(
            "GET", "api/requests/42", Answer(200, {"now": fake.now, "request": {**detail, **wrong}})
        )
        reader.sources()
        reader.go("#/requests/42")
        assert page.exists(".load-failure"), wrong
        assert not page.exists(".content section")


WHY = {
    "changed": "The source has other settings now than those the client asked for. You see the "
    "ones of now. This request cannot be confirmed.",
    "removed": "The source was removed. This request cannot be confirmed.",
    "unreadable": "The source's settings cannot be read, so they cannot be shown. This request "
    "cannot be confirmed.",
    "asker_off": "The client that asked for this is switched off. This request cannot be "
    "confirmed while it is.",
    "invalid": "What was asked for is not there any more, or cannot be done from here. This "
    "request cannot be confirmed.",
    "not_counted": "Nobody has counted in the last 24 hours what this would remove. Ask for a "
    "count first.",
}


def check_why(why: str, reader: Reader, page: Page, fake: RequestConsole) -> None:
    asked = fake.ask("team-share", steps=[ENABLE], asker_off=why == "asker_off")
    row = fake.row("team-share")
    if why == "changed":
        row.schedule = "5 * * * *"
    elif why == "removed":
        row.state, row.removed_at = "removed", "2026-12-22T14:10:00Z"
    elif why != "asker_off":
        asked.why_not = why
    text = reader.request(asked)
    assert text.startswith(WHY[why])  # above everything
    assert "is-alarm" in warned(page, WHY[why])
    shown = why not in ("removed", "unreadable")
    assert reader.titles() == (WHOLE if shown else SHORT)
    if not shown:
        assert reader.section("The source") == f"{WHY[why]} Open the source"
    assert "does not know" not in text
    assert ("5 * * * *" in text) is (why == "changed")


def test_why_it_cannot_be_confirmed(reader: Reader, page: Page, fake: RequestConsole) -> None:
    for why in WHY:
        fake.begin(why)
        check_why(why, reader, page, fake)


def check_credential(
    since: str, asked: bool, held: bool, reader: Reader, page: Page, fake: RequestConsole
) -> None:
    row = fake.row("issue-tracker")
    row.stored = {"console:token"} if held else set()
    steps = [CREDENTIALS, APPROVE] if asked else [APPROVE]
    text = reader.request(fake.ask(steps=steps, since={"console:token": since}))
    if not held:
        words, warns = ("To be entered.", False) if asked else (
            "Not stored, and this request does not ask for it.", True)  # fmt: skip
    else:
        words, warns = {
            "same": (f"{OWN}Approved for exactly these settings.", False),
            "changed": (
                f"{OWN}Stored earlier, and the settings have changed since it was approved.",
                True,
            ),
            "unknown": (
                f"{OWN}Stored earlier. Nobody has approved it for these settings, and it is not "
                "known for which address it was entered.",
                True,
            ),
        }[since]
    assert reader.section("Credentials") == f"Credential: console:token{words}"
    last = page.js("[...document.querySelectorAll('.places p')].at(-1).className")
    assert (last == "is-warning has-sign") is warns
    sign = page.js("getComputedStyle([...document.querySelectorAll('.places p')].at(-1),"
                   " '::before').content")  # fmt: skip
    assert (sign == '"! "') is warns
    assert "among the credentials below" not in text


def test_a_credential_of_the_console(reader: Reader, page: Page, fake: RequestConsole) -> None:
    for since, asked, held in itertools.product(
        ("same", "changed", "unknown"), (True, False), (True, False)
    ):
        fake.begin(since)
        check_credential(since, asked, held, reader, page, fake)


def test_a_step_that_names_a_credential_the_settings_do_not_have(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    names = ["console:other", "console:token", "other_file"]
    text = reader.request(fake.ask(steps=[{"action": "approve", "references": names}]))
    missing = "It is not among the credentials below."
    assert text.count(missing) == 2
    assert f"console:other{missing}Credential: console:tokenCredential: other_file{missing}" in text
    assert "is-warning" in warned(page, missing)
    # The request is not understood then (request_problems.js), so it cannot be confirmed here.
    above = "The request names a credential that the settings do not have: "
    assert page.text(".not-understood").startswith(f"{above}console:other{above}other_file")


def test_a_file_of_the_deployment(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """Its line and its step say where it would go, in the words of decision 3."""
    asked, row = ask_draft(fake)
    here = "https://wiki.example.org:443"
    known = "https://known.example.org:443"
    stored = "A credential that this deployment already has."
    before = "Credential: wiki_token"
    away = "Here it would go to an address that none of them is approved for: "
    maybe = away.replace("would", "may")
    first = user(
        "first", addresses=[origin("one.example.org"), origin("one.example.org", port=8443)]
    )
    one = "https://one.example.org:443 and https://one.example.org:8443"
    each = origin("example.org", scheme=None, port=None, subdomains=True)
    cases: list[tuple[str, tuple[Any, ...], int, str, str]] = [
        ("approved", (), 0, "Approved for exactly these settings.", ""),
        ("known", (user(), user("one", state="removed", current=False, addresses=[])), 0,
         f"Also used by team-wiki and one, which was removed, at the same address. {NOT_THIS}", ""),
        ("first", (), 0, f"{FIRST}{here}.", "is-warning"),
        ("changed", (), 0, "It was approved for other settings of this source. It is not known "
         f"whether the address was another one. Here it would go to {here}.", "is-alarm"),
        ("changed", (user(),), 0, f"Here it would go to {here}.Used by team-wiki at {known}.",
         "is-alarm"),
        ("new", (user(), first), 0,
         f"Used by team-wiki at {known}.Used by first at {one}.{away}{here}.", "is-alarm"),
        ("new", (user(current=False, addresses=[]),), 0,
         f"Used by team-wiki, not approved for it now.{maybe}{here}.", "is-alarm"),
        ("new", (user(current=None, addresses=[]),), 0,
         f"Used by team-wiki, its addresses were not looked at.{maybe}{here}.", "is-alarm"),
        ("new", (user(state="removed", current=False, addresses=[]),), 0,
         f"Used by team-wiki, which was removed.{maybe}{here}.", "is-alarm"),
        ("new", (user(name="n" * 200, name_cut=True),), 0, f"Used by {'n' * 200} (cut) at",
         "is-alarm"),
        ("new", (user(addresses=[each]),), 0,
         "Used by team-wiki at example.org and all its subdomains by http and https, at the usual "
         "port of each.", "is-alarm"),
    ]  # fmt: skip
    for more in (0, 1, 7):
        words = {0: "", 1: " and 1 more address", 7: " and 7 more addresses"}[more]
        cases.append(("new", (user(addresses_more=more),), 0, f"{known}{words}.", "is-alarm"))
    for more, words in ((1, "1 more source"), (3, "3 more sources")):
        five = tuple(user(f"wiki-{n}") for n in range(5))
        cases.append(("new", five, more, f"Used by {words}, not named here.{maybe}", "is-alarm"))
    for use, users, more, words, tone in cases:
        used(row, use, *users, more=more)
        reader.request(asked)
        line = reader.section("Credentials")
        assert line.startswith(before + stored), use
        assert words in line, (use, line)
        assert words in reader.section("What is asked for"), use
        bold = {"first": FIRST, "changed": "It was approved for other", "new": "none of them is"}
        if tone:
            assert tone in warned(page, bold[use])
        if use in ("changed", "new"):
            assert f"{here}." in page.text(".places .is-alarm strong")
        assert "does not know" not in page.text(".content")


def test_every_address_and_all_settings(reader: Reader, page: Page, fake: RequestConsole) -> None:
    asked, row = ask_draft(fake)
    places = [origin(), origin(port=8443), origin("xn--bcher-kva.example.org"),
              origin("192.0.2.7", scheme="http", port=8080), origin("[2001:db8::1]")]  # fmt: skip
    first = row.review()["addresses"][0]
    reviewed(row, addresses=[{**first, **place} for place in places], more=2, valid=False)
    fake.outside = True
    reader.request(asked)
    where = reader.section("Where the platform reads")
    for place in places:
        assert f"{place['scheme']}://{place['host']}:{place['port']}As written" in where
    assert "2 more addresses are not shown." in where
    row.shown, fake.outside = {}, False
    # 64 KiB of settings: whole, in a box of its own that scrolls.
    row.settings = {**WIKI, "spaces": [{"key": f"K{n}", "note": "x" * 50} for n in range(850)]}
    asked.digest = row.digest
    assert len(json.dumps(row.settings)) > 60_000
    reader.request(asked)
    text = page.text(".settings-text")
    assert json.loads(text) == row.settings
    assert f"As JSON, {text.count(chr(10)) + 1:d} lines." in page.text(".content")
    assert page.js("(() => { const e = document.querySelector('.settings-text');"
                   " return e.scrollHeight > e.clientHeight && e.clientHeight < 700; })()"
                   )  # fmt: skip


def test_blanks_in_the_settings(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """Several of them are written out, in names and in values, and it stays the same JSON."""
    asked, row = ask_draft(fake)
    odd = {"a  key": 'two  blanks, "quoted  too" \\  ', " ": " one", "in": [{"x   y": "   "}]}
    row.settings = {**WIKI, **odd}
    asked.digest = row.digest
    reader.request(asked)
    text = page.text(".settings-text")
    assert json.loads(text) == row.settings
    blank = r"\u0020"
    assert f'  "a {blank}key": "two {blank}blanks, \\"quoted {blank}too\\" \\\\ {blank}",' in text
    assert f'      "x {blank}{blank}y": " {blank}{blank}"' in text
    assert '  " ": " one",' in text
    # A number that this page can only show as another one, or as none.
    for number in (2**60, 10**400):
        row.settings = {**WIKI, "limit": number}
        asked.digest = row.digest
        above = "The settings hold a number that this page cannot show exactly."
        assert above in reader.request(asked)


def test_many_addresses(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """The words of a credential name the part with the addresses, from whichever part they are."""
    asked, row = ask_draft(fake)
    entry = row.review()["addresses"][0]
    use = {"name": "wiki_token", "use": "new", "used_by": [user()], "more": 0}
    many = [{**entry, **origin(f"h{n}.example.org")} for n in range(12)]
    reviewed(row, addresses=many, credentials=[use])
    text = reader.request(asked)
    assert text.count("each of the 12 addresses under 'Where the platform reads'.") == 2
    assert "Where the platform reads" in reader.titles()


def check_without_settings(state: str, reader: Reader, page: Page, fake: RequestConsole) -> None:
    moved(fake, state)
    text = reader.request(42)
    assert reader.titles() == SHORT
    assert reader.section("The source") == f"{WAITS_ONLY}Open the source"
    assert "The settings of the source" not in text
    assert not page.exists(".request-above")


def test_a_request_that_does_not_wait_has_no_settings(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    for state in contract.STATES[1:]:
        fake.begin(state)
        check_without_settings(state, reader, page, fake)


def test_nothing_is_sent_and_nothing_can_be_typed(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """Everything that can be clicked is, in the list and in a request in each state. The stub's
    fixture looks after every other test of this directory as well."""
    for state in contract.STATES:
        moved(fake, state)
    stub.forget()
    views = ["#/requests", *(f"#/requests/{each.number}" for each in fake.asked)]
    for view in views:
        reader.sources()
        reader.go(view)
        assert not page.exists("#main :is(input:not([type=radio]), textarea, select, form)")
        assert not page.exists("#main [contenteditable]")
        fake.asked[0].asked_at = f"2026-12-22T14:00:0{views.index(view)}Z"
        reader.refresh()
        page.js(
            "document.querySelectorAll('#main *').forEach(e => { e.addEventListener('click',"
            " (event) => { if (e.localName === 'a') event.preventDefault(); }); e.click(); })"
        )
        page.quiet()
    assert {each.method for each in stub.requests} == {"GET"}
