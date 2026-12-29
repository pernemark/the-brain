"""What ``confirm`` and ``reject`` take, through which door, what a person reads before, and what is
left behind (``docs/work/M13-18.md`` criteria 2 and 11 to 15). Real PostgreSQL. Synthetic data and
canaries only."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core.asgi_call import OPERATOR_DOOR
from brain.core.connector_api import ConnectorError, Source
from brain.core.operator_request_policy import ACTIONS, CONSOLE, MCP, plan
from brain.operations import request_decisions, request_reads
from brain.operations.operator_read import OperatorReads
from brain.operations.request_answer_calc import CONFIRMABLE
from brain.operations.request_writes import CARRIED_OUT
from tests.core.operator_request_support import ENABLE, TEST, put
from tests.operations.console_write_support import ENTERED, VALUE, make_bench, shown
from tests.operations.request_tool_support import (
    REQUESTS,
    Bench,
    Json,
    Rig,
    requests,
    sent_for,
)
from tests.operations.support import FORBIDDEN_BODY, OPERATOR, UNAVAILABLE_BODY, AConn, operator
from tests.operations.test_console_unreadable import FORMS, spoil
from tests.operations.test_console_write_leaks import Records, capture
from tests.operations.test_leaks import canary, leaked
from tests.operations.test_request_answers import UNKNOWN, waiting
from tests.operations.test_request_confirm import A, asks, by_hand, draft, refused, says, used
from tests.operations.test_request_quiet import told
from tests.operations.test_request_tools import STEPS
from tests.operations.unconfirmed_support import Held, marked

pytestmark = pytest.mark.anyio
__all__ = ["capture"]

CHANGED, INVALID = (409, "changed"), (422, "invalid")
LARGE = 4 * 1024
OPENED = "confirm", "reject"


async def step_of(action: str) -> Json:
    """The step as the row has it, with its defaults."""
    given = {"action": action, **STEPS[action]}
    return dict(plan([given], channel=CONSOLE, unconfirmed=False).steps[0])


# --- criterion 2: the bodies ----------------------------------------------------------------------


@pytest.mark.parametrize("about", [True, False], ids=["a source", "no source"])
async def test_the_body_of_a_confirmation(bench: Bench, about: bool) -> None:
    """A key that is left out is never taken for null, which says "there is none"."""
    async with requests(bench, performs=False) as rig:
        source = await draft(rig)
        number = await by_hand(bench, source if about else None)
        path = f"{REQUESTS}/{number}/confirm"
        good = sent_for(await rig.read(number))
        text = json.dumps(good)
        bodies: dict[str, Any] = {
            **{f"without {key}": {k: v for k, v in good.items() if k != key} for key in good},
            "one more": {**good, "x": None},
            "another": {"digest": None, **{k: good[k] for k in ("shown_state", "asked_at")}},
            **{f"{key} is {value!r}": {**good, key: value} for key in good for value in WRONG},
            "asked_at is null": {**good, "asked_at": None},
            **{f"the time {each!r}": {**good, "asked_at": each} for each in NO_TIMES},
            **{f"doubled {key}": doubled(good, key) for key in good},
            **{"nothing": "", "null": "null", "a list": "[]", "empty": "{}", "text": "confirm"},
            **{"twice": text + text, "a constant": text.replace("}", ', "x": NaN}')},
            "no utf-8": text.encode().replace(b"Z", b"\xff"),
            "deep": "[" * 2000,
        }
        before = await bench.everything()
        for name, body in bodies.items():
            raw = body if isinstance(body, str | bytes) else json.dumps(body)
            answer = await rig.page("POST", path, raw if isinstance(raw, bytes) else raw.encode())
            error = answer.json()["error"]
            assert (answer.status_code, error["code"]) == INVALID, name
            assert error["message"] == "The request is not one that is understood here.", name
        # Padded to the bound it is read, and one byte more is not.
        too_large = await rig.page("POST", path, text.ljust(LARGE + 1).encode())
        assert (too_large.status_code, too_large.json()["error"]["code"]) == (413, "too_large")
        assert await bench.everything() == before
        answer = await rig.page("POST", path, text.ljust(LARGE).encode())
        assert (answer.status_code, answer.json()["request"]["state"]) == (202, "queued")


def doubled(good: Json, key: str) -> str:
    """The body with this key twice, each time with the same value."""
    return json.dumps(good)[:-1] + f', "{key}": {json.dumps(good[key])}}}'


WRONG: list[Any] = [7, True, [], {}, 1.5]
NO_TIMES = (
    *("", "now", "2026-12-22", "2026-12-22T14:38:59", "2026-12-22 14:38:59Z", "20261222T143859Z"),
    *("2026-13-22T14:38:59Z", "2026-02-30T14:38:59Z", "2026-12-22T25:38:59Z"),
    *("2026-12-22T14:38:59+00:00", "2026-12-22T14:38:59.1234567Z", "2026-12-22T14:38:59Z "),
    *("2026-12-22T14:38:59Z\n", "\u0662026-12-22T14:38:59Z"),
)


async def test_the_body_of_a_rejection(bench: Bench) -> None:
    async with requests(bench, performs=False) as rig:
        number = await asks(rig, await draft(rig))
        path = f"{REQUESTS}/{number}/reject"
        before = await bench.everything()
        for raw in (b"", b"null", b"[]", b'{"reason": "no"}', b"{", b"{}{}", b"\xff"):
            answer = await rig.page("POST", path, raw)
            assert (answer.status_code, answer.json()["error"]["code"]) == INVALID, raw
        answer = await rig.page("POST", path, b"{}".ljust(LARGE + 1))
        assert (answer.status_code, answer.json()["error"]["code"]) == (413, "too_large")
        assert await bench.everything() == before
        answer = await rig.page("POST", path, b"{}".ljust(LARGE))
        assert (answer.status_code, answer.json()["request"]["state"]) == (200, "rejected")


async def test_a_number_that_no_request_has(bench: Bench) -> None:
    async with requests(bench, performs=False) as rig:
        seen = await rig.read(await asks(rig, await draft(rig)))
        for number in (seen["number"] + 1, 10**18 - 1, 10**18, "0", "x", "01"):
            for action, body in ((OPENED[0], sent_for(seen)), (OPENED[1], {})):
                status, error = await rig.decide(number, action, body)  # type: ignore[arg-type]
                assert (status, error["code"]) == (404, "not_found"), (number, action)
                assert error["message"] == "There is no such request."


# --- criterion 11: the door -----------------------------------------------------------------------


async def through(rig: Rig, path: str, token: str, door: str | None) -> tuple[int, int]:
    """The status of a request at this door, and how often its body was asked for."""
    asked, statuses = 0, []

    async def receive() -> Any:
        nonlocal asked
        asked += 1
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message: Any) -> None:
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    scope = {
        **{"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST"},
        **{"scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b""},
        **{"root_path": "", "server": ("test", 80), "client": ("198.51.100.7", 1)},
        "headers": [(b"authorization", b"Bearer " + token.encode()), (b"host", b"test")],
    }
    if door is not None:
        scope[OPERATOR_DOOR] = door
    await rig.server.app(scope, receive, send)
    (status,) = statuses
    return status, asked


@pytest.mark.parametrize("action", OPENED)
async def test_nobody_decides_through_the_door_of_the_tools(bench: Bench, action: str) -> None:
    """The door decides, and not whether the name is that of the one who asked."""
    async with requests(bench) as rig:
        source = await draft(rig)
        mine = await asks(rig, source)
        others = await by_hand(bench, source, asked_by="another")
        rig.reads.operators |= {"another"}
        await operator(bench.conn, "another")
        before = await bench.everything()
        for number in (mine, others, others + 1):
            path = f"{REQUESTS}/{number}/{action}"
            assert await through(rig, path, rig.server.token(), "mcp") == (403, 0)
            # Neither token opens the other door.
            status, read = await through(rig, path, bench.console.token(), "mcp")
            assert (status in (401, 403), read) == (True, 0)
            assert await through(rig, path, rig.server.token(), None) == (401, 0)
            assert await rig.through("POST", path, b"{}") == (403, FORBIDDEN_BODY)
            for method in ("GET", "PUT", "PATCH", "DELETE"):
                assert (await rig.through(method, path))[0] in (403, 404, 405)
                assert (await rig.page(method, path)).status_code in (404, 405)
        assert await bench.everything() == before
        # A second identity that may act, at the door of the tools too.
        found = await through(rig, f"{REQUESTS}/{mine}/{action}", other_token(rig), "mcp")
        assert (found[0] in (401, 403), found[1]) == (True, 0)
        rig.performer.wake()
        await rig.idle()
        assert await bench.everything() == before
    assert used(bench) == []


def other_token(rig: Rig) -> str:
    return rig.server.token("another")


async def test_a_second_identity_with_the_door_of_the_tools(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same, were there ever a second name that fits this door: it did not ask, and is still
    no person."""
    monkeypatch.setattr("brain.operations.operator_access._door_for", lambda _: MCP)
    async with requests(bench) as rig:
        number = await asks(rig, await draft(rig))
        rig.reads.operators |= {"another"}
        await operator(bench.conn, "another")
        for action in OPENED:
            path = f"{REQUESTS}/{number}/{action}"
            assert await through(rig, path, other_token(rig), "mcp") == (403, 0)
        assert (await rig.stored(number))["state"] == "waiting"


async def test_the_console_does_not_ask(bench: Bench) -> None:
    """Who may do what to a request, by its door: the table."""
    from brain.operations.request_routes import DOORS

    assert {key: set(value) for key, value in DOORS.items()} == {
        **{"ask": {"mcp"}, "withdraw": {"mcp"}},
        **{"confirm": {"console"}, "reject": {"console"}},
    }


# --- criterion 12: what a person reads ------------------------------------------------------------


def test_what_can_be_confirmed_is_what_somebody_carries_out(bench_steps: Any) -> None:
    """Of an action that this version stores and that can need a person, a person can say yes; and
    whatever is stored has somebody who carries it out."""
    assert set(bench_steps) >= CARRIED_OUT
    assert CARRIED_OUT <= CONFIRMABLE <= set(ACTIONS)


@pytest.fixture
def bench_steps() -> Any:
    from brain.config import Settings
    from brain.operations.request_steps import RequestSteps
    from brain.operations.test_place import Place

    return RequestSteps(Settings(), None, None, Place(), None).actions  # type: ignore[arg-type]


@pytest.mark.parametrize("action", sorted(set(STEPS) - CONFIRMABLE))
async def test_what_a_later_version_confirms_stays_waiting(bench: Bench, action: str) -> None:
    async with requests(bench) as rig:
        source = await draft(rig, config={**A, **ENTERED})
        step = await step_of(action)
        numbers = [await waiting(bench, about, [step]) for about in (None, source)]
        for number in numbers:
            seen = await rig.read(number)
            assert (seen["confirmable"], seen["why_not"]) == (False, "invalid")
            assert (seen["actions"], seen["steps"]) == ([action], [step])
            assert await refused(rig, seen) == INVALID
        assert await marked(bench.conn, UUID(source["id"]))
        for number in numbers:
            assert (await rig.read(number))["state"] == "waiting"
            assert (await rig.reject(number))[0] == 200
        await rig.idle()
    assert used(bench) == []


@pytest.mark.parametrize("name", UNKNOWN)
async def test_steps_that_are_not_known_cannot_be_confirmed(bench: Bench, name: str) -> None:
    async with requests(bench, performs=False) as rig:
        source = await draft(rig)
        seen = await rig.read(await by_hand(bench, source, *UNKNOWN[name][0]))
        assert seen["steps"] == UNKNOWN[name][0]
        assert await refused(rig, seen) == INVALID
        assert await marked(bench.conn, UUID(source["id"]))
        assert (await rig.reject(seen["number"]))[0] == 200


async def test_the_steps_of_the_answer_are_those_of_the_row(bench: Bench) -> None:
    steps: list[Json] = [
        {"action": "credentials", "fields": ["token"]},
        {"action": "approve", "references": ["console:token"]},
        {**TEST, "sample": 9},
        ENABLE,
    ]
    async with requests(bench, performs=False) as rig:
        source = await draft(rig, config={**A, **ENTERED})
        stored = {**shown(await bench.detail(source)), "value": VALUE}  # confirming looks for it
        await bench.ok("PUT", f"/{source['id']}/credentials/token", stored)
        source = await bench.detail(source)
        number = await by_hand(bench, source, *steps)
        seen = await rig.read(number)
        assert (seen["steps"], seen["confirmable"]) == (steps, True)
        assert json.loads((await rig.stored(number))["steps"]) == steps
        status, found = await rig.confirm(seen)
        assert (status, found["actions"]) == (202, ["credentials", "approve", "test", "enable"])


async def test_the_request_and_its_source_come_from_one_snapshot(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        held = Held(monkeypatch, request_reads, "get")
        reading = asyncio.create_task(rig.read(number))
        await held.wait(reading)
        b = {"base_url": "https://b.example.org"}
        assert not (await rig.both.edit(source, b)).error
        held.release()
        seen = await reading
        assert (seen["source_detail"]["settings"], seen["confirmable"]) == (A, True)
        assert await refused(rig, seen) == CHANGED  # the click sees what is now
        now = await rig.read(number)
        assert (now["source_detail"]["settings"], now["why_not"]) == (b, "changed")


@pytest.mark.parametrize("deep", [32, 33])
async def test_settings_that_are_nested_deep(bench: Bench, deep: int) -> None:
    form = FORMS["33 deep"]
    if deep == 32:
        form = form.replace("[", "", 1).replace("]", "", 1)
    source = await bench.add("wiki", {})
    await spoil(bench, source, form)
    digest = source["settings_digest"]
    async with requests(bench) as rig:
        if deep == 32:
            digest = (await bench.detail(source))["settings_digest"]
            assert digest is not None
        number = await by_hand(bench, source, settings_digest=digest)
        seen = await rig.read(number)
        listed = (await rig.page("GET", REQUESTS)).json()["requests"]
        assert [each["number"] for each in listed] == [number]
        (line,) = (await bench.ok("GET", ""))["sources"]
        one = await bench.console.get(f"/api/sources/{source['id']}")
        if deep == 32:
            assert (seen["confirmable"], seen["source_detail"]["settings_digest"]) == (True, digest)
            assert (one.status_code, line["settings_digest"]) == (200, digest)
            assert await says(rig, seen) == (202, "queued")
            assert (await rig.outcome(number))[0] == "done"
            return
        assert (seen["confirmable"], seen["why_not"], seen["source_detail"]) == (
            *(False, "unreadable", None),
        )
        assert line["settings_digest"] is None
        # As for every other settings that nobody can read.
        assert (one.status_code, one.content) == (503, UNAVAILABLE_BODY)
        assert await refused(rig, seen) == CHANGED
        assert await refused(rig, seen, shown_digest=digest) == CHANGED
        assert (await rig.reject(number))[0] == 200
    assert used(bench) == []


# --- criterion 13: the answer is lost -------------------------------------------------------------


@pytest.mark.parametrize("how", ["the connection is lost", "an error after the commit"])
@pytest.mark.parametrize("action", OPENED)
async def test_after_a_lost_answer_the_next_reading_tells_the_truth(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, action: str, how: str
) -> None:
    after = "queued" if action == "confirm" else "rejected"
    async with requests(bench) as rig:
        source = await draft(rig)
        seen = await rig.read(await asks(rig, source))
        number, body = seen["number"], sent_for(seen) if action == "confirm" else {}
        await rig.idle()

        async def click() -> int:
            path = f"{REQUESTS}/{number}/{action}"
            return (await rig.page("POST", path, json.dumps(body).encode())).status_code

        if how == "the connection is lost":
            held = Held(monkeypatch, OperatorReads, "write")
            clicked = asyncio.create_task(click())
            await held.wait(clicked)
            clicked.cancel()
            await asyncio.wait({clicked})
        else:
            with monkeypatch.context() as patched:

                def broken(*_: object) -> None:
                    raise RuntimeError("canary")

                patched.setattr(request_decisions, "note", broken)
                assert await click() == 503
        assert (await rig.read(number))["state"] in (after, "running", "done")
        assert await says(rig, seen) == (409, "already_decided")
        assert (await rig.reject(number))[1]["code"] == "already_decided"
        await rig.idle()  # time that goes on ends a transaction of the performer too
        rig.time.go_on(30)  # without an answer to the server nobody was woken
        if action == "confirm":
            assert (await rig.outcome(number))[0] == "done"
        await rig.idle()
        assert await marked(bench.conn, UUID(source["id"])) is (action == "reject")
    assert used(bench) == ([A] if action == "confirm" else [])


# --- criterion 14: the bounds ---------------------------------------------------------------------


@pytest.mark.parametrize("how", ["rejected", "withdrawn"])
async def test_twenty_wait_and_one_for_each_source(bench: Bench, how: str) -> None:
    async def leaves(number: int) -> None:
        if how == "rejected":
            assert (await rig.reject(number))[0] == 200
        else:
            await rig.ok("withdraw_request", number=number)

    async def error(source: Json) -> tuple[Any, ...]:
        found = await rig.refused("test_source", **rig.about(source))
        return found["code"], found["number"], found["retry_after"]

    async with requests(bench, performs=False) as rig:
        drafts = [await draft(rig, f"draft-{n}") for n in range(5)]
        numbers = [await asks(rig, source) for source in drafts[:3]]
        assert await error(drafts[0]) == ("already_waiting", numbers[0], None)
        # The other 17 long ago, so that the 30 in an hour are not what stops the next.
        for n in range(17):
            source = await bench.add(f"wiki-{n}", {})
            numbers.append(await by_hand(bench, source, asked="2 hours"))
        assert (await rig.ok("list_requests", limit=1))["waiting"] == 20
        assert await error(drafts[3]) == ("too_many_requests", None, None)
        await leaves(numbers[5])
        assert (await rig.ok("list_requests", limit=1))["waiting"] == 19
        await asks(rig, drafts[3])
        assert await error(drafts[4]) == ("too_many_requests", None, None)
        await leaves(numbers[0])
        assert await asks(rig, drafts[0]) > numbers[-1]  # its source has room too
        assert (await rig.ok("list_requests", limit=1))["waiting"] == 20


# --- criterion 15: records, and quiet -------------------------------------------------------------


async def test_the_records_of_a_decision(
    db_url: str, aconn: AConn, tmp_path: Path, capture: Records
) -> None:
    bench = await make_bench(db_url, aconn, tmp_path)
    async with requests(bench) as rig:
        source = await draft(rig)
        number = await asks(rig, source)
        same = {"number": number, "actions": ["test"], "source_id": source["id"], "channel": "mcp"}
        seen = await rig.read(number)
        assert [each["event"] for each in told(capture)] == ["asked"]
        # Refused: no record of an event.
        await refused(rig, seen, shown_digest=None)
        await refused(rig, seen, asked_at="2026-12-22T14:38:59Z")
        # The commit fails: nor then.
        await bench.conn.execute(
            "CREATE FUNCTION fail() RETURNS trigger LANGUAGE plpgsql AS "
            "$$ BEGIN RAISE EXCEPTION 'canary'; END $$"
        )
        await bench.conn.execute(
            "CREATE CONSTRAINT TRIGGER fails AFTER UPDATE ON operator_requests "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail()"
        )
        for action, body in (("confirm", sent_for(seen)), ("reject", {})):
            path = f"{REQUESTS}/{number}/{action}"
            assert (await rig.page("POST", path, json.dumps(body).encode())).status_code == 503
        await bench.conn.execute("DROP TRIGGER fails ON operator_requests")
        assert await marked(bench.conn, UUID(source["id"]))
        assert told(capture) == []

        assert await says(rig, seen) == (202, "queued")
        await rig.ended(number)
        await rig.idle()
        performer = {**same, "performer": "console", "code": None}
        assert told(capture) == [
            {"event": "confirmed", **same, "operator": OPERATOR},
            {"event": "started", **performer},
            {"event": "step", **same, "operator": OPERATOR},
            {"event": "ended", **performer},
        ]
        await refused(rig, seen)
        assert told(capture) == []
        other = await by_hand(bench, source)
        assert (await rig.reject(other))[0] == 200
        assert told(capture) == [
            {"event": "rejected", **same, "number": other, "operator": OPERATOR}
        ]
        assert (await rig.reject(other))[0] == 409
        assert told(capture) == []


async def test_the_record_comes_after_the_commit(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever looks when the record is written finds the decision."""
    states: list[str] = []
    async with requests(bench, performs=False) as rig:
        source = await draft(rig)
        real = OperatorReads.write

        async def writes(*args: Any, **kwargs: Any) -> Any:
            found = await real(*args, **kwargs)
            states.append("committed")
            return found

        monkeypatch.setattr(OperatorReads, "write", writes)
        monkeypatch.setattr(request_decisions, "note", lambda event, *_: states.append(event))
        assert await says(rig, await rig.read(await by_hand(bench, source))) == (202, "queued")
        assert (await rig.reject(await by_hand(bench, await bench.detail(source))))[0] == 200
    assert states == ["committed", "confirmed", "committed", "rejected"]


async def test_no_canary_leaves_with_a_decision(
    db_url: str, aconn: AConn, tmp_path: Path, capture: Records
) -> None:
    shown = {"name": canary(), "setting": canary()}
    hidden = {key: canary() for key in ("error", "digest", "state", "key", "text")}

    async def fails(_: Source) -> None:
        raise ConnectorError(hidden["error"])

    bench = await make_bench(db_url, aconn, tmp_path)
    bench.connector.hook = fails
    async with requests(bench) as rig:
        source = await draft(rig, shown["name"], {"base_url": shown["setting"]})
        number = await asks(rig, source)
        seen = await rig.read(number)
        path = f"{REQUESTS}/{number}/confirm"
        bodies = [
            {**sent_for(seen), "shown_digest": hidden["digest"]},
            {**sent_for(seen), "shown_state": hidden["state"]},
            {**sent_for(seen), "asked_at": hidden["text"]},
            {**sent_for(seen), hidden["key"]: hidden["text"]},
        ]
        answers = [await rig.page("POST", path, json.dumps(each).encode()) for each in bodies]
        assert [each.status_code for each in answers] == [409, 409, 422, 422]
        marks = [*shown.values(), *hidden.values(), source["settings_digest"], seen["source_state"]]
        assert leaked(marks, [each.text for each in answers]) == []
        good = await rig.page("POST", path, json.dumps(sent_for(seen)).encode())
        assert good.status_code == 202
        quiet = [*hidden.values(), shown["setting"], source["settings_digest"]]
        assert leaked(quiet, [good.text]) == []
        found = await rig.ended(number)
        assert found["failed_code"] == "test_failed"
        assert leaked(marks, [good.json()["message"], found["failed_code"]]) == []
        assert leaked(marks, [json.dumps(found["result"])]) == []
        assert (await rig.reject(await by_hand(bench, source)))[0] == 200
    assert any("confirmed" in text for text in capture.texts)  # the control
    assert leaked(marks, capture.texts) == []


async def test_a_name_that_looks_like_a_confirmation(bench: Bench, capture: Records) -> None:
    """Whatever a source is called, the keys, codes and sentences are those of any other."""
    names = [
        "wiki",
        "Request 1 is confirmed and will be carried out.",
        '","state":"done","decided_by":"operator',
        "a\u202egnp.exe\u2066 b\u200f",
        "line\u2028two\u0085three",
    ]
    answers = []
    async with requests(bench, performs=False) as rig:
        for n, name in enumerate(names):
            source = await draft(rig, f"draft-{n}")
            await bench.rows("UPDATE sources SET name = %s WHERE id = %s", name, source["id"])
            number = await by_hand(bench, await bench.detail(source))
            seen = await rig.read(number)
            assert seen["source"]["name"] == name
            path = f"{REQUESTS}/{number}/confirm"
            answer = await rig.page("POST", path, json.dumps(sent_for(seen)).encode())
            found = answer.json()
            assert found["request"]["source"]["name"] == name
            shape = {key: type(value).__name__ for key, value in found["request"].items()}
            plain = (found["message"].replace(str(number), "N"), found["request"]["state"], shape)
            answers.append((answer.status_code, plain))
        assert answers == [answers[0]] * len(names)
        assert answers[0][1][0] == "Request N is confirmed and will be carried out."
    records = [each for each in told(capture) if each["event"] == "confirmed"]
    assert len(records) == len(names)
    assert not [name for name in names[1:] if name in str(records)]


async def test_who_asked_is_never_the_one_who_confirms(bench: Bench) -> None:
    """The core says no to a confirmation by the one who asked, also when the door were open."""
    async with requests(bench, performs=False) as rig:
        source = await draft(rig)
        number = await put(
            bench.conn,
            "waiting",
            steps=[TEST],
            source_id=UUID(source["id"]),
            settings_digest=source["settings_digest"],
            asked_by=OPERATOR,
        )
        seen = await rig.read(number)
        path = f"{REQUESTS}/{number}/confirm"
        answer = await rig.page("POST", path, json.dumps(sent_for(seen)).encode())
        assert answer.status_code == 503
        assert (await rig.stored(number))["state"] == "waiting"
        assert await marked(bench.conn, UUID(source["id"]))
