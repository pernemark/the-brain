"""A client's requests take their turn and leave the console to the person (``docs/work/M13-17.md``,
amendment 8): the turns with a made-up clock, and the doors with real PostgreSQL and barriers.
Synthetic data only."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from brain.core.asgi_edge import Gone
from brain.core.catalog import source_overview
from brain.operations import (
    console_actions,
    console_checks,
    console_writes,
    credential_uses,
    mcp_limits,
    mcp_server,
)
from brain.operations.console_body_policy import MAX_WALKED_BYTES
from brain.operations.mcp_args_policy import AppCall
from brain.operations.mcp_limits import RateLimited
from brain.operations.mcp_turns import LONGEST_PAUSE, Turns
from tests.mcp.support import Told
from tests.operations.console_write_support import Bench, until
from tests.operations.mcp_write_support import Doors, code, doors
from tests.operations.unconfirmed_support import until_a_lock

pytestmark = pytest.mark.anyio

FOR_EVER = 1e6


class Line:
    """Requests that work until they are let go, on a clock that only the test and the pauses
    move."""

    def __init__(self, longest: float = FOR_EVER) -> None:
        self.now = 1000.0
        self.pauses: list[float] = []
        self.turns = Turns(longest, lambda: self.now, self._sleep)
        self.at_work: list[str] = []
        self.begun: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}

    async def _sleep(self, seconds: float) -> None:
        self.pauses.append(round(seconds, 6))
        self.now += seconds

    async def _ask(self, name: str) -> None:
        async with self.turns.turn():
            self.begun.append(name)
            self.at_work.append(name)
            assert self.at_work == [name]  # one at a time
            try:
                await self.gates[name].wait()
                if name.startswith("raises"):
                    raise ValueError(name)
            finally:
                self.at_work.remove(name)

    async def come(self, *names: str) -> None:
        for name in names:
            self.gates[name] = asyncio.Event()
            self.tasks[name] = asyncio.create_task(self._ask(name))
            await settled()

    async def end(self, name: str, after: float = 0.0) -> None:
        self.now += after
        self.gates[name].set()
        await asyncio.wait([self.tasks[name]])
        await settled()


async def settled() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def test_four_begin_in_the_order_in_which_they_came() -> None:
    line = Line()
    await line.come("a", "b", "c", "d")
    assert line.begun == ["a"]
    for name, begun in (("a", "ab"), ("b", "abc"), ("c", "abcd"), ("d", "abcd")):
        await line.end(name)
        assert "".join(line.begun) == begun


async def test_the_pause_is_as_long_as_the_request_and_at_most_a_second() -> None:
    line = Line()
    await line.come("a", "b", "c", "d")
    await line.end("a", after=0.25)
    await line.end("b", after=7.0)
    await line.end("c")
    assert (line.pauses, LONGEST_PAUSE) == ([0.25, 1.0], 1.0)
    line.now += 0.5
    await line.end("d", after=0.5)
    line.now += 0.3  # some of the pause is over when the next one comes
    await line.come("e")
    await line.end("e")
    assert line.pauses == [0.25, 1.0, 0.7]
    await line.come("f")
    assert line.begun[-1] == "f"
    assert line.pauses == [0.25, 1.0, 0.7]


async def test_no_pause_follows_a_turn_whose_client_had_left() -> None:
    line = Line()

    async def left() -> None:
        async with line.turns.short_turn():
            line.now += 0.5
            raise Gone

    with pytest.raises(Gone):
        await left()
    await line.come("a")
    assert (line.begun, line.pauses) == (["a"], [])


async def test_a_pause_that_was_too_short_goes_on() -> None:
    """A sleep may end a little early."""
    now, slept = [0.0], []

    async def early(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds / 2 if len(slept) < 3 else seconds

    turns = Turns(FOR_EVER, lambda: now[0], early)
    async with turns.turn():
        now[0] += 0.8
    async with turns.turn():
        assert now[0] == pytest.approx(1.6)
    assert slept == pytest.approx([0.8, 0.4, 0.2])


@pytest.mark.parametrize("how", ["raises", "cancelled at work", "cancelled while it waits"])
async def test_the_next_one_begins_however_the_last_one_ended(how: str) -> None:
    line = Line()
    await line.come("raises", "b", "c")
    if how == "raises":
        await line.end("raises")
        assert isinstance(line.tasks["raises"].exception(), ValueError)
    elif how == "cancelled at work":
        line.tasks["raises"].cancel()
        await settled()
    else:
        line.tasks["b"].cancel()
        await settled()
        assert line.begun == ["raises"]
        await line.end("raises")
        assert line.begun == ["raises", "c"]
        return
    assert line.begun == ["raises", "b"]


async def test_who_waits_too_long_is_told_to_come_again_and_begins_nothing() -> None:
    line = Line(longest=0.01)
    await line.come("a", "b")
    with pytest.raises(RateLimited) as told:
        await line.tasks["b"]
    assert told.value.seconds == 1
    assert told.value.__cause__ is None
    await line.end("a")
    await line.come("c")
    assert line.begun == ["a", "c"]


async def test_who_waits_too_long_in_the_pause_gives_the_turn_back() -> None:
    now = 0.0

    async def never(_: float) -> None:
        await asyncio.Event().wait()

    turns = Turns(0.01, lambda: now, never)
    async with turns.turn():
        now += 0.5
    for _ in range(2):  # the second is not held back by the first
        with pytest.raises(RateLimited):
            async with turns.turn():
                raise AssertionError("it began")
    now += 0.5
    async with turns.turn():
        pass


# --- the doors ------------------------------------------------------------------------------------


@asynccontextmanager
async def turn_is_held(both: Doors) -> AsyncIterator[asyncio.Task[Told]]:
    """An edit of a draft waits for its row, and holds the turn."""
    bench = both.bench
    source = await both.add("held", {"a": 1})
    async with await bench.connection() as other, other.transaction():
        await other.execute("SELECT 1 FROM sources WHERE name = 'held' FOR UPDATE")
        editing = asyncio.create_task(both.edit(source, {"a": 2}))
        await until_a_lock(bench.conn)
        yield editing
        assert not editing.done()
    assert not (await editing).error


async def test_neither_the_page_nor_the_stop_waits_for_a_turn(bench: Bench) -> None:
    async with doors(bench) as both:
        first = await both.bench.add("first")
        second = await both.bench.add("second")
        await bench.conn.execute("UPDATE sources SET enabled = true")
        async with turn_is_held(both):
            asked = len(both.server.asked)
            others = [asyncio.create_task(both.call("list_sources")) for _ in range(3)]
            await settled()
            assert (await both.bench.post(first, "disable"))["source"]["state"] == "draft"
            assert len((await both.bench.ok("GET", ""))["sources"]) == 3
            assert (await both.bench.detail(first))["state"] == "draft"
            assert (await both.one("disable_source", second))["source"]["state"] == "draft"
            assert [each.path for each in both.server.asked[asked:]] == [
                f"/api/sources/{second['id']}/disable"
            ]
            assert not any(each.done() for each in others)
        assert [(await each).error for each in others] == [False] * 3


@pytest.mark.parametrize(
    ("held", "other"), [("list_gaps", "get_source"), ("get_source", "list_gaps")]
)
async def test_a_long_read_has_turns_of_its_own(
    bench: Bench, held: str, other: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate, asked = asyncio.Event(), []
    real = mcp_server._Tools._ask

    async def ask(tools: Any, scope: Any, made: AppCall) -> tuple[str, str]:
        asked.append(made.path)
        if len(asked) == 1:
            await gate.wait()
        return await real(tools, scope, made)

    async with doors(bench) as both:
        source = (await both.bench.add("wiki"))["id"]
        monkeypatch.setattr(mcp_server._Tools, "_ask", ask)
        first = asyncio.create_task(both.call(held, source=source))
        await until(lambda: len(asked) == 1)
        second = asyncio.create_task(both.call(held, source=source))
        assert not (await both.call(other, source=source)).error
        assert (len(asked), first.done(), second.done()) == (2, False, False)
        gate.set()
        assert not (await first).error
        assert not (await second).error
        assert len(asked) == 3


@pytest.mark.parametrize("tool", ["add_source", "list_sources"])
async def test_a_turn_that_does_not_come_is_refused_and_nothing_is_done(
    bench: Bench, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such a call counts for none of the other limits of the writes."""
    monkeypatch.setattr(mcp_server, "Turns", lambda _: Turns(0.05, lambda: 0.0))
    monkeypatch.setattr(mcp_limits, "WRITES_A_MINUTE", 3)
    monkeypatch.setattr(mcp_limits, "ADDED_AN_HOUR", 2)
    async with doors(bench, limits=True) as both:
        arguments = bench.definition("more") if tool == "add_source" else {}
        async with turn_is_held(both):
            asked = len(both.server.asked)
            for _ in range(3):
                assert (await both.call(tool, **arguments)).text == "rate_limited 1"
            assert len(both.server.asked) == asked
        assert await bench.rows("SELECT name FROM sources") == [("held",)]
        assert not (await both.call("add_source", **bench.definition("last"))).error


async def test_a_client_that_leaves_while_it_waits_leaves_the_line(bench: Bench) -> None:
    async with doors(bench) as both:
        async with turn_is_held(both):
            waits = asyncio.create_task(both.call("add_source", **bench.definition("left")))
            behind = asyncio.create_task(both.call("list_sources"))
            await settled()
            waits.cancel()
            await asyncio.wait([waits])
        assert not (await behind).error
        assert await bench.rows("SELECT name FROM sources") == [("held",)]


# --- what the stop answers ------------------------------------------------------------------------


async def test_the_stop_reads_and_works_out_nothing_of_the_settings(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also of a source whose settings cannot be read, whose stop was a 503 after the commit."""
    async with doors(bench) as both:
        source = await both.add("wiki", {"n": 1})
        await bench.conn.execute(
            "UPDATE sources SET enabled = true, "
            "config = ('{\"canary\": 1' || repeat('0', 400) || '.5}')::jsonb"
        )

        async def never(*_: Any, **__: Any) -> None:
            raise AssertionError("the settings were looked at")

        for module, name in (
            (source_overview, "overview"),
            (credential_uses, "review"),
            (console_actions, "detail_answer"),
        ):
            monkeypatch.setattr(module, name, never)
        for _ in range(2):  # off already is no error
            found = await both.one("disable_source", source)
            assert found["source"] == {"id": source["id"], "name": "wiki", "state": "draft"}
            assert set(found) == {"now", "source"}
        assert await bench.rows("SELECT enabled FROM sources") == [(False,)]


async def test_the_state_after_a_stop_is_that_of_the_page(bench: Bench) -> None:
    async with doors(bench) as both:
        source = await both.bench.add("wiki")
        await bench.conn.execute(
            "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status) "
            "SELECT id, 'incremental', now(), now(), 'succeeded' FROM sources"
        )
        told = await both.one("disable_source", source)
        assert told["source"]["state"] == (await both.bench.detail(source))["state"] == "off"


# --- settings that are not walked -----------------------------------------------------------------


def of_size(size: int, char: str) -> dict[str, list[str]]:
    """Settings that are ``size`` bytes of compact JSON in UTF-8."""
    text = char * (999 // len(char.encode()))  # and its quotes and a comma: 1,002 at most
    texts = [text] * (size // 1_002 - 1)
    left = size - json_size({"a": [*texts, ""]})
    config = {"a": [*texts, "x" * left]}
    assert (json_size(config), left < 9_000) == (size, True)
    return config


def json_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


@pytest.mark.parametrize("char", ["x", "\u7ef4"], ids=["ASCII", "outside ASCII"])
async def test_over_128_kib_the_settings_are_not_walked(
    bench: Bench, char: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    walked = []
    for module in (console_checks, console_writes):
        real = module.check_shape

        def noted(definition: Any, real: Any = real) -> None:
            walked.append(definition.name)
            real(definition)

        monkeypatch.setattr(module, "check_shape", noted)
    async with doors(bench) as both:
        source = await both.add("small", {"a": 1})
        most, more = (of_size(MAX_WALKED_BYTES + extra, char) for extra in (0, 1))
        calls: dict[str, Callable[[dict[str, list[str]]], dict[str, Any]]] = {
            "add_source": lambda config: bench.definition("new", config),
            "check_source": lambda config: bench.definition("small", config),
            "edit_source": lambda config: {
                "source": source["id"],
                **both.bench.edit_by_a_client(source, config),
            },
        }
        for tool, arguments in calls.items():
            walked.clear()
            assert await both.refused(tool, **arguments(more)) == "too_large"
            assert walked == []
            assert await both.refused(tool, **arguments(most)) == "too_large"  # for 64 KiB
            assert len(walked) == 1
        # The console has the bound of a request alone.
        await both.bench.add("page", more)


async def test_the_schedules_of_settings_that_large_are_the_persons_alone(bench: Bench) -> None:
    async with doors(bench) as both:
        most, more = (of_size(MAX_WALKED_BYTES + extra, "x") for extra in (0, 1))
        for name, config, wanted in (("most", most, ""), ("more", more, "too_large")):
            source = await both.bench.add(name, config)
            told = await both.edit(source, config, schedule="0 * * * *")
            assert (code(told) if told.error else "") == wanted
            checked = bench.definition(name, config, schedule="1 * * * *")
            told = await both.call("check_source", **checked)
            assert (code(told) if told.error else "") == wanted
            detail = await both.bench.detail(source)
            edited = await both.bench.edited(detail, config, schedule="2 * * * *")
            assert edited["schedule"] == "2 * * * *"
