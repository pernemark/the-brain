"""The list of requests (criterion 3, and criterion 8 for the list)."""

from __future__ import annotations

from typing import Any

from tests.console.fake import Row
from tests.console.fake_requests import ENABLE, OVER, TEST, RequestConsole, result
from tests.console.page import Page
from tests.console.request_page.reader import NOTICE, Reader
from tests.console.stub import Answer, Stub

ROWS = ".request-row"
STATES = {
    "waiting": ("Waiting", "until 2026-12-23 14:00 UTC"),
    "queued": ("Queued", "until 2026-12-23 14:00 UTC"),
    "running": ("Running", ""),
    "done": ("Done", ""),
    "failed": ("Failed", ""),
    "rejected": ("Rejected", ""),
    "withdrawn": ("Withdrawn", ""),
    "expired": ("Expired", ""),
    "lost": ("Lost", ""),
}


def moved(fake: RequestConsole, state: str, **more: Any) -> None:
    """One more request, in this state."""
    by = None if state in ("waiting", "withdrawn") else "operator"
    if state == "done":
        more = {"result": result(("enable", "done", None)), **more}
    if state == "failed":
        more = {"result": result(("enable", "failed", "busy")), "failed_code": "busy", **more}
    fake.ask(steps=[ENABLE]).moved(state, by, **more)


def state_of(page: Page, number: int) -> list[str]:
    """The three lines of the state of a row."""
    found = page.js(
        "[...document.querySelector($0).querySelectorAll('.request-line')].map(e => e.textContent)",
        f"a[href='#/requests/{number}']",
    )
    assert isinstance(found, list)
    return found


def places(page: Page) -> dict[str, list[float]]:
    """Where each row is, in the document."""
    found = page.js(
        "Object.fromEntries([...document.querySelectorAll($0)].map(e => { const r ="
        " e.getBoundingClientRect(); return [e.getAttribute('href'),"
        " [r.x, r.y + scrollY, r.width, r.height]]; }))",
        ROWS,
    )
    assert isinstance(found, dict)
    return found


def numbers(page: Page) -> list[int]:
    return [int(each.rsplit("/", 1)[1]) for each in places(page)]


def test_a_row_says_what_who_when_and_how_it_stands(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    fake.ask()
    fake.ask("team-share", steps=[TEST], channel="console", asked_by="operator")
    fake.ask(None, steps=[ENABLE])
    for state in STATES:
        moved(fake, state)
    reader.requests_list("All")
    assert numbers(page) == sorted((each.number for each in fake.asked), reverse=True)
    texts = page.texts(".request-body")[::-1]
    assert texts[0] == (
        "Request 42Enter credentials · Approve credentials · Test the connection · Switch on"
        "Name issue-tracker Type JiraAsked over MCP by operator-mcp, 2026-12-22 14:00 UTC"
    )
    assert "Name team-share Type File shareAsked in the console by operator," in texts[1]
    assert "Switch onNo sourceAsked" in texts[2]
    for number, state in enumerate(STATES, start=45):
        assert state_of(page, number) == [*STATES[state], ""], state
    reader.requests_list()
    assert numbers(page) == [45, 44, 43, 42]
    assert not page.exists("#main button")  # nothing is decided here, and there is no older one
    # The whole row leads to the request.
    page.click(None, "a[href='#/requests/43'] .request-state")
    page.wait("location.hash === '#/requests/43'")


def test_no_request_at_all(reader: Reader, page: Page, fake: RequestConsole) -> None:
    reader.requests_list()
    assert page.texts("#main .nothing") == ["No request waits for a person."]
    page.click("All", "label")
    page.wait_text("No requests yet.")
    fake.ask()
    reader.refresh()
    page.wait_text("1 new request")
    assert not page.exists("#main .nothing")
    assert not page.exists(ROWS)
    new = fake.asked.pop()  # taken back before anybody saw it
    reader.refresh()
    assert (page.texts("#main .nothing"), reader.notice()) == (["No requests yet."], "")
    fake.asked.append(new)
    reader.refresh()
    page.click("Show them")
    page.wait("document.querySelector($0)", ROWS)
    assert reader.notice() == ""


def test_a_refresh_changes_rows_where_they_are(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    page.size(1280, 900)
    asked = [fake.ask(steps=[ENABLE]) for _ in range(4)]
    for tab, width in (("Waiting", 1280), ("All", 1280), ("Waiting", 360), ("All", 360)):
        page.size(width, 900)
        for each in asked:
            each.moved("waiting", None)
        fake.asked = [*asked]
        reader.requests_list(tab)
        page.focus(f"{ROWS}[href='#/requests/43']")
        before, order = places(page), numbers(page)
        where = page.point(f"{ROWS}[href='#/requests/43']")
        # One new request, one that is decided elsewhere, and one in another state.
        fake.ask()
        asked[1].moved("queued")
        asked[2].moved("rejected")
        reader.refresh()
        page.wait_text("1 new request")
        assert places(page) == before
        assert numbers(page) == order == [45, 44, 43, 42]
        gone = ["No longer waiting", "", ""]
        waits = ["Waiting", "until 2026-12-23 14:00 UTC", ""]
        assert state_of(page, 42) == waits
        assert state_of(page, 45) == waits
        if tab == "Waiting":
            assert state_of(page, 43) == state_of(page, 44) == gone
        else:
            assert state_of(page, 43) == ["Queued", waits[1], ""]
            assert state_of(page, 44) == ["Rejected", "", ""]
        assert page.js("document.activeElement.getAttribute('href')") == "#/requests/43"
        # The same click leads to the same request.
        page.mouse("mouseMoved", *where)
        page.mouse("mousePressed", *where)
        page.mouse("mouseReleased", *where)
        page.wait("location.hash === '#/requests/43'")
        reader.requests_list(tab)
        fake.ask()
        reader.refresh()
        page.wait_text("1 new request")
        page.click("Show them")
        page.wait("document.querySelector($0)", f"{ROWS}[href='#/requests/47']")
        shown = [47, 46, 45, 42] if tab == "Waiting" else [47, 46, 45, 44, 43, 42]
        assert numbers(page) == shown
        assert not page.exists("button", "Show them")
        assert page.js("document.activeElement.tagName") == "H1"


def test_requests_that_are_pushed_out(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """51 new ones: nothing is said about what is not in the answer, but how old it is."""
    for state in STATES:
        moved(fake, state)
    fake.now = "2026-12-22T14:39:00Z"
    reader.requests_list("All")
    before = places(page)
    for _ in range(51):
        fake.ask(steps=[ENABLE])
    fake.now = "2026-12-22T14:41:00Z"
    reader.refresh()
    page.wait_text("At least 50 new requests")
    for number, state in enumerate(STATES, start=42):
        old = "" if state in OVER and state != "lost" else "As read at 2026-12-22 14:39 UTC"
        assert state_of(page, number) == [*STATES[state], old], state
    assert places(page) == before
    assert "No longer waiting" not in page.visible_text()
    # In the answer again: its state is as new as the answer.
    fake.asked = fake.asked[:9]
    reader.refresh()
    page.wait_text("Lost")
    assert state_of(page, 42) == [*STATES["waiting"], ""]
    assert reader.notice() == ""


def test_waiting_ones_behind_the_end_of_an_answer(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """More wait than one answer has. One that is behind its end may still wait; one that stands
    before the end and is not there does not. What comes up from behind is not new."""
    asked = [fake.ask(steps=[ENABLE]) for _ in range(52)]
    reader.requests_list()
    assert (numbers(page)[0], numbers(page)[-1]) == (93, 44)
    asked[-1].moved("queued")
    reader.refresh()
    assert state_of(page, 93) == ["No longer waiting", "", ""]
    assert reader.notice() == ""  # 43 is in the answer now, and is older than all of these
    fake.ask(steps=[ENABLE])
    fake.ask(steps=[ENABLE])
    reader.refresh()
    page.wait_text("2 new requests")
    fake.now = "2026-12-22T15:00:00Z"
    fake.ask(steps=[ENABLE])
    reader.refresh()
    page.wait_text("3 new requests")
    assert state_of(page, 44)[0] == "Waiting"
    assert state_of(page, 44)[2] == "As read at 2026-12-22 14:39 UTC"
    assert state_of(page, 93)[0] == "No longer waiting"


def test_one_that_does_not_wait_any_more_stays_so(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """Also when the answer ends before it later on, and says nothing of it."""
    asked = [fake.ask(steps=[ENABLE]) for _ in range(50)]
    reader.requests_list()
    asked[0].moved("queued")
    reader.refresh()
    assert state_of(page, 42) == ["No longer waiting", "", ""]
    for _ in range(3):
        fake.ask(steps=[ENABLE])
    reader.refresh()
    page.wait_text("3 new requests")
    assert state_of(page, 43)[2] == "As read at 2026-12-22 14:39 UTC"
    assert state_of(page, 42) == ["No longer waiting", "", ""]


def test_older_ones(reader: Reader, page: Page, stub: Stub, fake: RequestConsole) -> None:
    for _ in range(120):
        fake.ask(steps=[ENABLE])
    reader.requests_list("All")
    assert len(numbers(page)) == 50
    stub.forget()
    page.click("Older")
    page.wait("document.querySelectorAll($0).length === 100", ROWS)
    assert stub.lines() == ["GET api/requests?before=112&limit=50"]
    assert reader.notice() == "Read at 2026-12-22 14:39 UTC."
    # From now on there is no refresh.
    stub.forget()
    fake.ask(steps=[ENABLE])
    reader.refresh()
    assert not [line for line in stub.lines() if "limit=50" in line]
    held = stub.hold("GET", ".*before.*")
    page.click("Older")
    held.wait_arrived()
    page.click("Older")
    held.release()
    page.wait("document.querySelectorAll($0).length === 120", ROWS)
    assert numbers(page) == list(range(161, 41, -1))
    assert not page.exists("button", "Older")
    assert page.js("document.activeElement.getAttribute('href')") == "#/requests/61"
    page.click("Read again")
    page.wait("document.querySelectorAll($0).length === 50", ROWS)
    assert numbers(page)[0] == 162
    assert reader.notice() == ""
    # A page that does not come: the rows stay, and it can be asked for again.
    stub.once("GET", ".*before.*", Answer(503, {}))
    page.click("Older")
    page.wait("document.querySelector('#toasts [role=alert]')")
    assert len(numbers(page)) == 50
    page.click("Older")
    page.wait("document.querySelectorAll($0).length === 100", ROWS)


def test_an_answer_to_an_earlier_question_is_not_used(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    """A refresh that arrives after "Older" or after another filter."""
    for _ in range(60):
        fake.ask(steps=[ENABLE])
    moved(fake, "done")
    reader.requests_list("All")
    held = stub.hold("GET", r"api/requests\?limit=50")
    page.tick()
    held.wait_arrived()
    page.click("Older")
    page.wait("document.querySelectorAll($0).length === 61", ROWS)
    fake.ask()
    held.release()
    page.quiet()
    assert reader.notice().startswith("Read at ")
    page.click("Read again")
    page.wait("document.querySelectorAll($0).length === 50", ROWS)
    fake.ask(steps=[ENABLE])
    held = stub.hold("GET", r"api/requests\?limit=50")
    page.tick()
    held.wait_arrived()
    page.click("Waiting", "label")
    page.wait("!document.querySelector($0)", f"{ROWS}[href='#/requests/102']")
    reader.settled()
    held.release()
    page.quiet()
    assert 102 not in numbers(page)
    assert reader.notice() == ""


def test_another_request_with_a_number_that_was_there(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """After a restore of the database a number can be given again: it is another request."""
    asked = fake.ask(steps=[ENABLE])
    for key, value in (
        ("asked_at", "2026-12-22T14:30:00Z"),
        ("asked_by", "operator-two"),
        ("channel", "console"),
        ("steps", [TEST]),
        ("row", fake.row("docs-site")),
        ("row", None),
    ):
        reader.requests_list()
        before = page.text(".request-body")
        old = getattr(asked, key)
        setattr(asked, key, value)
        reader.refresh()
        page.wait_text("1 new request")
        assert page.text(".request-body") == before, key
        assert state_of(page, 42) == ["No longer waiting", "", ""]
        setattr(asked, key, old)
    # Under "All" nothing is known of the one that was there.
    reader.requests_list("All")
    asked.asked_at = "2026-12-22T14:30:00Z"
    reader.refresh()
    page.wait_text("1 new request")
    assert state_of(page, 42) == [*STATES["waiting"], "As read at 2026-12-22 14:39 UTC"]


def test_a_list_that_does_not_come(
    reader: Reader, page: Page, stub: Stub, fake: RequestConsole
) -> None:
    fake.ask()
    stub.once("GET", ".*limit=50", Answer(503, {}))
    reader.go("#/requests")
    assert page.exists("[role=alert]", "The service is not ready. Try again in a moment.")
    reader.refresh()  # does nothing: the failure has its own button
    assert page.exists(".load-failure")
    assert (reader.notice(), page.exists(".content")) == ("", False)
    page.click("Try again")
    page.wait("document.querySelector($0)", ROWS)
    line = {**fake.asked[0].line(), "number": 2**53}
    bodies: list[dict[str, Any]] = [
        {"requests": [line]},
        {"requests": [{**line, "number": 42, "source": "x"}]},
        {"requests": {}},
        {"next": 0},
        {"waiting": None},
    ]
    for body in bodies:
        whole = {"now": fake.now, "requests": [], "next": None, "waiting": 0, **body}
        stub.once("GET", ".*limit=50", Answer(200, whole))
        reader.sources()
        reader.go("#/requests")
        assert page.exists(".load-failure"), body
    # A refresh that fails says so once, and the rows stay.
    reader.requests_list()
    for _ in range(2):
        stub.once("GET", ".*limit=50", Answer(503, {}))
        reader.refresh()
    assert reader.toasts() == ["Could not refresh. The data shown is from 2026-12-22 14:39 UTC."]
    assert numbers(page) == [42]


def test_what_the_list_does_not_know(reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.outside = True
    asked = fake.ask(steps=[ENABLE, {"action": "levitate"}])
    reader.requests_list("All")
    assert "Switch onThis page does not know this action: levitate. Use the page" in page.text(ROWS)
    before = places(page)
    asked.state = "paused"
    reader.refresh()
    page.wait_text("Not known to this page")
    assert state_of(page, 42) == ["Not known to this page", "paused", "Use the page of the server."]
    assert places(page) == before
    asked.state, asked.steps = "waiting", [{"x": 1}]
    asked.channel, asked.row = "pigeon", Row("odd", "gopher")
    reader.requests_list("All")
    text = page.text(".request-body")
    assert "This page does not know what this asks for. Use the page that came" in text
    assert "Asked over pigeon by operator-mcp" in text
    assert "Type gopher" in text
    assert set(page.texts(f"{ROWS} .client-text")) == {"pigeon", "gopher", "odd"}


def check_name(length: int, reader: Reader, page: Page, fake: RequestConsole) -> None:
    fake.ask("docs-site", steps=[ENABLE])
    fake.row("docs-site").name = "\U0001d4c3" * length
    reader.requests_list()
    shown = page.text(f"{ROWS} .client-text")
    assert shown == "\U0001d4c3" * 80
    assert (" (cut)" in page.text(ROWS)) is (length > 80)
    assert page.exists(NOTICE)


def test_a_long_name_is_cut_and_says_so(reader: Reader, page: Page, fake: RequestConsole) -> None:
    for length in (80, 81):
        fake.begin(length)
        check_name(length, reader, page, fake)


def test_a_name_of_characters_that_show_nothing(
    reader: Reader, page: Page, fake: RequestConsole
) -> None:
    """Written out it is long, and still nothing inside the link of a row takes the focus."""
    fake.ask("docs-site", steps=[ENABLE])
    fake.row("docs-site").name = "\U000e0041" * 80
    reader.requests_list()
    assert page.text(f"{ROWS} .client-text") == r"\udb40\udc41" * 80
    assert "(cut)" not in page.text(ROWS)
    assert not page.exists(f"{ROWS} [tabindex]")
    assert not page.exists(f"{ROWS} .is-long")


def test_a_request_that_waits_again(reader: Reader, page: Page, fake: RequestConsole) -> None:
    """The state is that of the last answer that has the request."""
    asked = fake.ask(steps=[ENABLE])
    reader.requests_list()
    fake.asked.clear()
    reader.refresh()
    assert state_of(page, 42)[0] == "No longer waiting"
    fake.asked.append(asked)
    reader.refresh()
    assert state_of(page, 42)[0] == "Waiting"
    for _ in range(50):
        fake.ask(steps=[ENABLE])
    reader.refresh()
    assert state_of(page, 42)[2] == "As read at 2026-12-22 14:39 UTC"
