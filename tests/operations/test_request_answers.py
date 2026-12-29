"""What the list and one request say (``docs/work/M13-29.md`` criteria 3 and 10, amendments 6 and 7
and the second of 2026-12-26), for rows in every state that the owner of the table put there. Each
answer is held against the contract by ``request_tool_support``. Synthetic data only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.operations.operator_access import MCP_NAME
from brain.operations.request_answer_calc import CONFIRMABLE
from brain.operations.request_shown_policy import WITH_FORM
from tests.core.operator_request_support import ENABLE, OTHER_DIGEST, STORED, TEST, insert, put
from tests.operations.console_write_support import ENTERED
from tests.operations.request_tool_support import (
    REQUESTS,
    Bench,
    Json,
    put_ended,
    requests,
)
from tests.operations.support import operator
from tests.operations.test_console_unreadable import FORMS, spoil
from tests.operations.test_request_tools import STEPS

pytestmark = pytest.mark.anyio

STATES = ("waiting", "queued", "running", "done", "failed", "rejected", "withdrawn", "expired")
PAINT = {"action": "paint", "colour": "red"}
UNKNOWN: dict[str, tuple[list[Json], list[str]]] = {
    "an unknown action": ([PAINT], ["paint"]),
    "a step without one": ([{"no": "action"}], []),
    "a number for one": ([{"action": 7}], ["7"]),
    "a good one before it": ([TEST, {**TEST, "depth": 9}, PAINT], ["test", "test", "paint"]),
}


async def a_row(bench: Bench, state: str, steps: list[Json], **columns: Any) -> int:
    """A row that is shown as ``state``."""
    if state in ("done", "failed"):
        code = "invalid" if state == "failed" else None
        return await put_ended(bench.conn, state, steps, code, **columns)
    return await put(bench.conn, state, steps=steps, **columns)


# --- each state -----------------------------------------------------------------------------------


@pytest.mark.parametrize("needs_person", [True, False])
async def test_each_state_is_shown_alike_in_the_list_and_alone(
    bench: Bench, needs_person: bool
) -> None:
    source = UUID((await bench.add("wiki", {}))["id"])
    wanted = {}
    for state in STORED:
        number = await a_row(bench, state, [ENABLE], needs_person=needs_person, source_id=source)
        wanted[number] = "expired" if state == "too old" else state
    async with requests(bench, performs=False) as rig:
        listed = await rig.ok("list_requests")
        assert {each["number"]: each["state"] for each in listed["requests"]} == wanted
        assert (listed["next"], listed["waiting"]) == (None, 1)
        assert [each["number"] for each in listed["requests"]] == sorted(wanted, reverse=True)
        for line in listed["requests"]:
            assert line["actions"] == ["enable"]
            found = await rig.get(line["number"])
            assert {key: found[key] for key in line} == line
            assert (found["steps"], found["result"] is None) == (
                [ENABLE],
                line["state"] not in ("done", "failed"),
            )
            # Through the console the same bytes.
            answer = await rig.page("GET", f"{REQUESTS}/{line['number']}")
            assert answer.content == rig.server.answered[-1].body
        assert (await rig.page("GET", REQUESTS)).json() == listed


async def test_the_sentence_of_each_state(bench: Bench) -> None:
    """With the number, and no other value. "Confirmed" only when somebody did."""
    async with requests(bench, performs=False) as rig:
        seen = {}
        for state in STORED:
            for person in (True, False):
                number = await a_row(bench, state, [ENABLE], needs_person=person)
                told = (await rig.ok("get_request", number=number))["message"]
                assert str(number) in told
                seen[told.replace(str(number), "N")] = state
        assert len(seen) == 10  # nine states, and two sentences for the one in the queue
        assert "Request N is confirmed and will be carried out." in seen
        assert "Request N is in the queue and will be carried out." in seen


# --- a request that waits ------------------------------------------------------------------------


async def waiting(bench: Bench, source: Json | None, steps: list[Json], **columns: Any) -> int:
    about: Json = {}
    if source is not None:
        about = {
            "source_id": UUID(source["id"]),
            "settings_digest": source["settings_digest"],
        }
    return await put(bench.conn, "waiting", steps=steps, **{**about, **columns})


async def test_what_a_person_reads_before_confirming(bench: Bench) -> None:
    source = await bench.add("wiki", {**ENTERED, "embed_token_ref": "mounted"})
    fields: list[Json] = [{"action": "credentials", "fields": ["token"]}, TEST, ENABLE]
    number = await waiting(bench, source, fields)
    async with requests(bench) as rig:
        found = await rig.get(number)
        assert (found["confirmable"], found["why_not"], found["asker_off"]) == (True, None, False)
        assert found["steps"] == fields
        assert found["source_detail"]["settings"] == source["settings"]
        entered, mounted = found["credentials"]
        assert entered == {
            **{"name": "console:token", "field": "token", "stored": False, "stored_at": None},
            **{"settings_since": "unknown", "asked": True},
        }
        assert mounted == {
            **{"name": "mounted", "field": None, "stored": None, "stored_at": None},
            **{"settings_since": "unknown", "asked": False},
        }
        source = await bench.approve(await bench.store(source))
        found = await rig.get(number)
        assert found["credentials"][0]["stored"] is True
        (told,) = [each for each in source["references"] if each["name"] == "console:token"]
        assert found["credentials"][0]["stored_at"] == told["stored_at"] is not None
        assert [each["settings_since"] for each in found["credentials"]] == ["same", "same"]
        await bench.edited(source, {**ENTERED, "embed_token_ref": "mounted", "page": "2"})
        found = await rig.get(number)
        assert [each["settings_since"] for each in found["credentials"]] == ["changed", "changed"]
        assert (found["confirmable"], found["why_not"]) == (False, "changed")


async def test_why_nobody_can_confirm_it_the_first_that_fits(bench: Bench) -> None:
    """One reason after the other is taken away, in the order of the contract."""
    source = await bench.add("wiki", {})
    other = await bench.add("other", {})
    known = await waiting(bench, source, [ENABLE])
    unknown = await waiting(bench, source, [PAINT])
    broken = await waiting(bench, other, [ENABLE])
    async with requests(bench) as rig:

        async def reasons(*numbers: int) -> list[str | None]:
            """As a person sees them: the client may be switched off."""
            found = []
            for number in numbers:
                answer = (await rig.page("GET", f"{REQUESTS}/{number}")).json()["request"]
                assert answer["confirmable"] is (answer["why_not"] is None)
                assert answer["asker_off"] is (answer["why_not"] == "asker_off")
                found.append(answer["why_not"])
            return found

        assert await reasons(known, unknown, broken) == [None, "invalid", None]
        edited = await bench.edited(source, {"page": "2"})
        assert await reasons(known, unknown) == ["changed", "changed"]
        await bench.edited(edited, {})
        assert await reasons(known, unknown) == [None, "invalid"]
        await spoil(bench, other, FORMS["integer"])
        assert await reasons(broken) == ["unreadable"]
        await bench.ok("DELETE", f"/{source['id']}")
        assert await reasons(known, unknown) == ["removed", "removed"]
        await operator(bench.conn, MCP_NAME, enabled=False)
        assert await reasons(known, unknown, broken) == ["asker_off"] * 3


async def test_who_asked_is_switched_off(bench: Bench) -> None:
    """In every state: disabled in the catalog, or not on the list of this process."""
    async with requests(bench, performs=False) as rig:
        numbers = [
            await a_row(bench, state, [ENABLE], asked_by=by)
            for state in STORED
            for by in (MCP_NAME, "not-listed")
        ]
        await operator(bench.conn, "not-listed")
        for enabled in (True, False):
            await operator(bench.conn, MCP_NAME, enabled=enabled)
            for number in numbers:
                found = (await rig.page("GET", f"{REQUESTS}/{number}")).json()["request"]
                off = found["asked_by"] == "not-listed" or not enabled
                assert found["asker_off"] is off
                if found["state"] == "waiting":
                    assert found["why_not"] == ("asker_off" if off else None)
                else:
                    assert found["why_not"] == "state"


# M13-25 shows what some of its actions would do; its own tests are about them.
PLAIN = sorted(set(STEPS) - set(WITH_FORM))


@pytest.mark.parametrize("action", PLAIN)
async def test_only_what_this_version_can_confirm_is_confirmable(bench: Bench, action: str) -> None:
    """The items that bring the other actions add them to ``CONFIRMABLE``."""
    plain = {"credentials", "approve", "test", "enable", "remove", "rebuild_index"}
    assert {*plain, *WITH_FORM} == CONFIRMABLE
    source = await bench.add("wiki", ENTERED)
    changed = await bench.add("changed", ENTERED)
    step = {"action": action, **STEPS[action]}
    if action == "test":
        step = TEST
    elif action == "rebuild_index":
        step |= {"lock_wait_seconds": 600, "grace_seconds": None}
    numbers = [await waiting(bench, None, [step])] if action not in CONFIRMABLE else []
    numbers.append(await waiting(bench, source, [step]))
    async with requests(bench) as rig:
        for number in numbers:
            found = await rig.get(number)
            can = action in CONFIRMABLE
            assert (found["confirmable"], found["why_not"]) == (can, None if can else "invalid")
            assert (found["steps"], found["proposed"]) == ([step], None)
        found = await rig.get(await waiting(bench, changed, [step], settings_digest=OTHER_DIGEST))
        assert (found["confirmable"], found["why_not"]) == (False, "changed")


# --- steps that this version does not know --------------------------------------------------------


@pytest.mark.parametrize("state", [*STATES, "lost"])
@pytest.mark.parametrize("name", UNKNOWN)
async def test_steps_that_are_not_known_are_shown(bench: Bench, name: str, state: str) -> None:
    steps, actions = UNKNOWN[name]
    source = await bench.add("wiki", {})
    about: Json = {"source_id": UUID(source["id"]), "settings_digest": source["settings_digest"]}
    good = [await a_row(bench, "waiting", [ENABLE], **about)]
    number = await a_row(bench, state, steps, **about)
    good.append(await a_row(bench, "done", [ENABLE], **about))
    async with requests(bench, performs=False) as rig:
        found = await rig.get(number)
        assert (found["steps"], found["actions"], found["state"]) == (steps, actions, state)
        reason = "invalid" if state == "waiting" else "state"
        assert (found["confirmable"], found["why_not"]) == (False, reason)
        lines = {each["number"]: each for each in (await rig.ok("list_requests"))["requests"]}
        assert set(lines) == {number, *good}
        assert lines[number]["actions"] == actions
        for each in good:
            assert (await rig.get(each))["actions"] == lines[each]["actions"] == ["enable"]


# --- criterion 10: the list -----------------------------------------------------------------------


async def test_250_requests_while_new_ones_come(bench: Bench) -> None:
    states = ("done", "withdrawn", "rejected")
    wanted = [await a_row(bench, states[n % 3], [ENABLE]) for n in range(250)]
    async with requests(bench, performs=False) as rig:
        for limit, state in ((None, None), (100, None), (7, "withdrawn")):
            given: Json = {} if limit is None else {"limit": limit}
            given |= {} if state is None else {"state": state}
            found: list[int] = []
            before = None
            while True:
                page = await rig.ok(
                    "list_requests", **given, **({} if before is None else {"before": before})
                )
                assert len(page["requests"]) <= (limit or 50)
                found += [each["number"] for each in page["requests"]]
                await a_row(bench, "withdrawn", [ENABLE])  # a new one, between any two pages
                if (before := page["next"]) is None:
                    break
            mine = [n for n in found if n in wanted]
            assert (
                mine
                == [n for k, n in enumerate(wanted) if state is None or states[k % 3] == state][
                    ::-1
                ]
            )
            assert len(found) == len(set(found))


@pytest.mark.parametrize(
    ("query", "field"),
    [
        *(("state=nope", "state"), ("state=", "state"), ("state=done&state=done", "state")),
        *(("before=0", "before"), ("before=x", "before"), ("before=" + "1" * 19, "before")),
        *(
            ("limit=0", "limit"),
            ("limit=101", "limit"),
            ("limit=1.0", "limit"),
            ("limit=", "limit"),
        ),
        *(("page=2", None), ("state", None), ("state=%ff", None), ("&", None)),
    ],
)
async def test_a_query_that_is_not_of_the_contract(
    bench: Bench, query: str, field: str | None
) -> None:
    async with requests(bench, performs=False) as rig:
        answer = await rig.page("GET", f"{REQUESTS}?{query}")
        assert answer.status_code == 422
        assert (answer.json()["error"]["code"], answer.json()["error"]["field"]) == (
            *("invalid", field),
        )


async def test_the_list_reads_nothing_of_what_the_steps_say(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hundred requests of 250 KiB each, so 25 MiB, and an answer of a few KiB of each row."""
    source = await bench.add("wiki", {})
    settings = {"text": "x" * 250_000}
    step = {"action": "edit", "settings": settings, "schedule": None, "reconcile_schedule": None}
    about: Json = {"source_id": UUID(source["id"]), "settings_digest": source["settings_digest"]}
    numbers = [await insert(bench.conn, steps=[step], **about) for _ in range(100)]
    read = 0

    def counted(real: Any) -> Any:
        async def fetches(cursor: Any, *args: Any) -> Any:
            nonlocal read
            found = await real(cursor, *args)
            read += len(repr(found))
            return found

        return fetches

    async with requests(bench, performs=False) as rig:
        for name in ("fetchone", "fetchall", "fetchmany"):
            monkeypatch.setattr(
                psycopg.AsyncCursor, name, counted(getattr(psycopg.AsyncCursor, name))
            )
        listed = await rig.ok("list_requests", limit=100)
        assert [each["number"] for each in listed["requests"]] == numbers[::-1]
        assert {tuple(each["actions"]) for each in listed["requests"]} == {("edit",)}
        assert 0 < read < 200_000
        read = 0
        await rig.get(numbers[0])  # the control: one alone is read whole
        assert read > 250_000
