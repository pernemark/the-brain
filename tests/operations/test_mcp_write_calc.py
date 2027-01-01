"""The pure parts of the tools that write (``docs/work/M13-17.md``): their limits by an injected
clock, how a call becomes a request, whether an edit goes through, and what the texts say."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest

from brain.connectors.confluence import config as confluence
from brain.connectors.confluencecloud import config as confluencecloud
from brain.connectors.files import config_policy as files
from brain.connectors.github import sync_config_policy as github
from brain.connectors.jira import config as jira
from brain.connectors.jiracloud import config as jiracloud
from brain.connectors.web import connector_config_policy as web
from brain.operations import mcp_limits, mcp_texts, mcp_write_texts
from brain.operations.console_edit_policy import PersonNeeded, same_settings, settings_to_write
from brain.operations.mcp_answer_calc import Refused as Answered
from brain.operations.mcp_args_policy import AppCall, app_call
from brain.operations.mcp_identity_texts import IDENTITY_TOOLS
from brain.operations.mcp_job_texts import JOB_TOOLS  # tests/operations/test_mcp_jobs.py
from brain.operations.mcp_limits import (
    ADDED_AN_HOUR,
    AT_ONCE,
    CALLS_A_MINUTE,
    STOPS_AT_ONCE,
    STOPS_WAITING,
    WRITES_A_MINUTE,
    Limits,
    RateLimited,
)
from brain.operations.mcp_limits_calc import Window
from brain.operations.operator_access import CONSOLE, MCP
from brain.operations.operator_read import STOPS, Operator
from brain.operations.operator_tools_policy import DIRECT, KINDS, served_tools

ID = "00000000-0000-4000-8000-00000000000a"
ON_REQUESTS = ("test_source", "withdraw_request")  # tests/operations/test_mcp_request_calc.py
WRITES = [
    name
    for name, kind in KINDS.items()
    if kind == DIRECT
    and name in served_tools()
    and name not in (*ON_REQUESTS, *IDENTITY_TOOLS, *JOB_TOOLS)
]


# --- the limits -----------------------------------------------------------------------------------


class Time:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def none() -> int:
    return 0


def made(clock: Time | None = None, lost: Callable[[], int] = none) -> Limits:
    return Limits(none, lost, clock or Time())


def write(limits: Limits, *, adds: bool = False, nothing: bool = False) -> int:
    """The seconds to wait, or 0 when the write went through."""
    try:
        with limits.write(adds=adds) as written:
            written.nothing = nothing
    except RateLimited as error:
        return error.seconds
    return 0


def test_the_tenth_write_of_a_minute_goes_through_and_no_more() -> None:
    clock = Time()
    limits = made(clock)
    assert [write(limits, adds=n % 2 == 0) for n in range(4)] == [0] * 4
    clock.now += 30
    assert [write(limits) for _ in range(6)] == [0] * 6
    assert [write(limits) for _ in range(3)] == [30] * 3  # a refused one does not count
    clock.now += 29.5
    assert write(limits, adds=True) == 1
    clock.now += 0.5
    assert [write(limits) for _ in range(5)] == [0, 0, 0, 0, 30]
    assert (WRITES_A_MINUTE, ADDED_AN_HOUR) == (10, 30)


def fill(limits: Limits, clock: Time, number: int) -> None:
    """``number`` added sources, as fast as the writes of a minute let them."""
    for each in range(number):
        if each % WRITES_A_MINUTE == 0:
            clock.now += 60
        assert write(limits, adds=True) == 0


def test_the_thirtieth_source_of_an_hour_goes_in_and_no_more() -> None:
    clock = Time()
    limits = made(clock)
    begun = clock.now + 60
    fill(limits, clock, 30)
    clock.now += 60
    left = int(begun + 3600 - clock.now)
    assert [write(limits, adds=True) for _ in range(2)] == [left, left]
    assert write(limits) == 0  # the other writes go on
    clock.now = begun + 3600
    assert [write(limits, adds=True) for _ in range(9)] == [0] * 9


def test_two_at_once_for_the_last_source_of_the_hour() -> None:
    clock = Time()
    limits = made(clock)
    fill(limits, clock, 29)
    clock.now += 60
    with limits.write(adds=True):  # its outcome is not known yet
        assert write(limits, adds=True) > 1


@pytest.mark.parametrize("error", [None, ValueError, asyncio.CancelledError])
def test_only_what_added_nothing_gives_its_place_back(error: type[BaseException] | None) -> None:
    clock = Time()
    limits = made(clock)
    fill(limits, clock, 29)
    clock.now += 60
    assert write(limits, adds=True, nothing=True) == 0  # refused: nothing was added
    if error is None:
        assert write(limits, adds=True) == 0  # an answer that says nothing of it
    else:
        with pytest.raises(error), limits.write(adds=True):
            raise error
    assert write(limits, adds=True) > 1
    assert write(limits, nothing=True) == 0  # no source: there is no such place
    clock.now += 60
    assert write(limits, adds=True) > 1


def test_the_place_that_is_given_back_is_its_own() -> None:
    window = Window(2, 10.0)
    first, second = window.take(1.0), window.take(1.0)
    window.give_back(second)
    window.give_back(second)
    assert window.wait(2.0) == 0
    third = window.take(5.0)
    assert window.wait(6.0) == 5
    window.give_back(first)
    assert window.wait(6.0) == 0
    window.take(6.0)
    assert window.wait(14.5) == 1
    assert window.wait(15.0) == 0
    window.give_back(third)  # over already
    assert window.wait(15.5) == 0


class Stops:
    """Calls of ``disable_source`` that wait inside until they are let go."""

    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self.inside: list[str] = []
        self.done: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}

    async def _stop(self, source: str) -> None:
        async with self.limits.stop(source):
            self.inside.append(source)
            await self.gates[source].wait()
        self.done.append(source)

    async def begin(self, *names: str) -> None:
        for name in names:
            self.gates[name] = asyncio.Event()
            self.tasks[name] = asyncio.create_task(self._stop(name))
        await turns()

    async def end(self, name: str) -> None:
        self.gates[name].set()
        await self.tasks[name]
        await turns()


async def turns() -> None:
    """Every task has gone on as far as it can."""
    for _ in range(20):
        await asyncio.sleep(0)


async def limited(limits: Limits, source: str) -> int:
    with pytest.raises(RateLimited) as told:
        async with limits.stop(source):
            pass
    return told.value.seconds


@pytest.mark.anyio
async def test_two_run_ten_wait_in_their_order_and_the_next_is_refused() -> None:
    limits = made()
    stops = Stops(limits)
    names = [str(number) for number in range(STOPS_AT_ONCE + STOPS_WAITING)]
    await stops.begin(*names)
    assert (stops.inside, STOPS_AT_ONCE, STOPS_WAITING) == (["0", "1"], 2, 10)
    assert await limited(limits, "x") == 1
    for name in ("1", "0", "5"):  # one that waits: at the moment one is for a source
        assert await limited(limits, name) == 1
    for name in names:
        await stops.end(name)
        assert len(stops.inside) - len(stops.done) <= 2
    assert stops.inside == names
    async with asyncio.timeout(5), limits.stop("1"), limits.stop("0"):
        pass


@pytest.mark.anyio
async def test_two_that_end_together_let_two_in() -> None:
    stops = Stops(made())
    await stops.begin("a", "b", "c", "d", "e")
    for name in ("a", "b"):
        stops.gates[name].set()
    await turns()
    assert stops.inside == ["a", "b", "c", "d"]


def test_only_a_stop_of_a_client_counts_as_one() -> None:
    """A switch-off of the page whose statement is lost takes none of the client's two places."""
    counted = {
        (door, stops): Operator("someone", door, stops=stops).counted
        for door in (CONSOLE, MCP)
        for stops in (False, True)
    }
    assert counted == {
        (CONSOLE, False): CONSOLE,
        (CONSOLE, True): CONSOLE,
        (MCP, False): MCP,
        (MCP, True): STOPS,
    }


@pytest.mark.anyio
async def test_the_stop_goes_through_with_every_other_limit_used_up() -> None:
    clock = Time()
    limits = Limits(lambda: AT_ONCE, none, clock)
    with pytest.raises(RateLimited), limits.call():
        pass
    limits = made(clock)
    for _ in range(CALLS_A_MINUTE - AT_ONCE):
        with limits.call():
            pass
    for _ in range(WRITES_A_MINUTE):
        assert write(limits) == 0
    held = [limits.call() for _ in range(AT_ONCE)]
    for each in held:
        each.__enter__()
    with pytest.raises(RateLimited), limits.call():
        pass
    async with asyncio.timeout(5), limits.stop("a"), limits.stop("b"):
        pass


@pytest.mark.anyio
async def test_one_that_leaves_the_queue_leaves_nothing_behind() -> None:
    limits = made()
    stops = Stops(limits)
    await stops.begin("a", "b", "c", "d", "e")
    stops.tasks["c"].cancel()  # the first that waits
    await turns()
    assert stops.inside == ["a", "b"]
    await stops.end("b")
    assert stops.inside == ["a", "b", "d"]
    await stops.begin("c")  # its source is free
    await stops.end("a")
    await stops.end("d")
    assert stops.inside == ["a", "b", "d", "e", "c"]
    stops.tasks["e"].cancel()  # one that runs
    await turns()
    await stops.begin("f")
    assert stops.inside[-1] == "f"


@pytest.mark.anyio
async def test_a_lost_stop_takes_one_of_the_two_places_until_it_has_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lost = 1
    limits = made(lost=lambda: lost)
    stops = Stops(limits)
    await stops.begin("a", "b")
    assert stops.inside == ["a"]
    monkeypatch.setattr(mcp_limits, "LOOK_AGAIN", 0.01)
    await stops.end("a")
    assert stops.inside == ["a", "b"]
    lost = 2
    await stops.end("b")
    await stops.begin("c")
    for _ in range(3):
        await asyncio.sleep(0.02)
    assert stops.inside == ["a", "b"]
    lost = 0  # nothing tells the queue: it looks
    async with asyncio.timeout(15):
        while stops.inside[-1] != "c":
            await asyncio.sleep(0.01)


# --- a call as a request --------------------------------------------------------------------------

NEW = {"name": "n", "connector_type": "web", "settings": {"a": [None, True, 1.0]}}
EDIT = {
    **{"source": ID, "expected_digest": "d", "settings": {"b": 1}},
    **{"schedule": None, "reconcile_schedule": "0 0 * * *"},
}


def request(name: str, arguments: Any) -> tuple[str, str, Any, str]:
    made: AppCall = app_call(name, arguments)
    assert made.query == ()
    assert made.shown("text") == "text"
    return made.method, made.path, json.loads(made.body), made.source


def test_a_body_is_compact_and_in_utf_8() -> None:
    """So the bound of a request, 256 KiB, comes after that of the settings, 128 KiB."""
    given = {"name": "\u7ef4", "connector_type": "web", "settings": {"a": [1, "\U0001f600"]}}
    body = app_call("add_source", given).body
    assert body is not None
    assert body.decode("utf-8") == (
        '{"name":"\u7ef4","connector_type":"web","settings":{"a":[1,"\U0001f600"]},'
        '"schedule":null,"reconcile_schedule":null}'
    )
    half = app_call("add_source", {**given, "name": "\ud800"}).body  # the route refuses it
    assert half is not None
    assert json.loads(half)["name"] == "\ud800"


def test_each_tool_is_one_request_of_the_console() -> None:
    body = {**NEW, "schedule": None, "reconcile_schedule": None}
    assert request("add_source", NEW) == ("POST", "/api/sources", body, "")
    assert request("check_source", NEW) == ("POST", "/api/sources/check", body, "")
    crons = {"schedule": "0 * * * *", "reconcile_schedule": None}
    assert request("add_source", {**NEW, **crons})[2] == {**body, **crons}
    body = {key: value for key, value in EDIT.items() if key != "source"}
    assert request("edit_source", EDIT) == ("PUT", f"/api/sources/{ID}", body, ID)
    for tool, action in (
        ("disable_source", "disable"),
        ("sync_source", "sync"),
        ("unapprove_source", "unapprove"),
    ):
        path = f"/api/sources/{ID}/{action}"
        assert request(tool, {"source": ID}) == ("POST", path, {}, ID)
    read = app_call("get_source", {"source": ID})
    assert (read.method, read.path, read.body, read.source) == (
        *("GET", f"/api/sources/{ID}"),
        *(b"", ID),
    )
    for source in (ID, "canary"):  # nothing of a query for the record (M13-20, decision 10)
        assert app_call("list_gaps", {"source": source}).source == ""


def refusal(name: str, arguments: Any) -> str:
    with pytest.raises(Answered) as told:
        app_call(name, arguments)
    assert told.value.__cause__ is None
    assert told.value.__context__ is None
    return told.value.detail


def deep() -> dict[str, Any]:
    found: dict[str, Any] = {}
    for _ in range(100_000):
        found = {"a": found}
    return found


@pytest.mark.parametrize("name", WRITES)
@pytest.mark.parametrize(
    "source", [ID.upper(), f"{ID}/remove", f"{ID}\n", f" {ID}", "wiki", "", "..", f"{{{ID}}}"]
)
def test_a_source_that_is_no_id_of_the_api_makes_no_request(name: str, source: str) -> None:
    if name != "add_source":
        assert refusal(name, {**(EDIT if name == "edit_source" else {}), "source": source}) == (
            "invalid source"
        )


def test_the_arguments_that_are_refused_here() -> None:
    for name in ("add_source", "check_source"):
        for key in NEW:
            assert refusal(name, {k: v for k, v in NEW.items() if k != key}) == f"invalid {key}"
        for key, value in (
            *(("name", 1), ("name", None), ("connector_type", ["web"]), ("settings", None)),
            *(("settings", "{}"), ("settings", []), ("schedule", 5), ("schedule", False)),
            *(("reconcile_schedule", {}), ("settings", deep())),
        ):
            assert refusal(name, {**NEW, key: value}) == f"invalid {key}"
        huge = {**NEW, "settings": {"a": int("9" * 4000) ** 2}}
        assert refusal(name, huge) == "invalid settings"
        assert refusal(name, {**NEW, "unconfirmed": False}).startswith("invalid")
        assert refusal(name, {**NEW, "door": "console"}).startswith("invalid")
    for key in EDIT:  # both schedules must be given: one that is forgotten would be taken away
        assert refusal("edit_source", {k: v for k, v in EDIT.items() if k != key}) == (
            f"invalid {key}"
        )
    for name in WRITES[2:]:
        assert refusal(name, {"source": ID, "expected_digest": "d"}).startswith("invalid")


IDENTITY_SETS = {"set_identity_sources": "sources", "set_identity_principals": "principals"}
ONE: dict[str, Any] = {"name": "reader", "expected_digest": "d"}


def test_an_identity_is_named_and_its_sets_are_given_whole() -> None:
    """M12-85: a set that is left out is refused, and so would not take everything away."""
    assert refusal("disable_service_identity", {}) == "invalid name"
    assert refusal("disable_service_identity", {"name": "reader", "source": ID}) == "invalid"
    for name, kind in IDENTITY_SETS.items():
        whole = {**ONE, kind: []}
        for key in whole:
            assert refusal(name, {k: v for k, v in whole.items() if k != key}) == f"invalid {key}"
        for value in (None, "wiki", [1]):
            assert refusal(name, {**ONE, kind: value}) == f"invalid {kind}"
        many = [f"a{number}" for number in range(10_000)]  # no bound in number (M13-42)
        assert app_call(name, {**ONE, kind: many}).method == "PUT"
        assert refusal(name, {**whole, "door": "console"}) == "invalid"
    texts = {tool.name: tool.description or "" for tool in mcp_texts.TOOLS}
    for name in ("disable_service_identity", *IDENTITY_SETS):
        assert "After `unavailable`, or a call without an answer, nobody knows" in texts[name]
    for name in IDENTITY_SETS:
        assert "**Anything that gives it something that it does not hold" in texts[name]


# --- whether an edit goes through -----------------------------------------------------------------

OTHER = [
    ({"a": True}, {"a": 1}),
    ({"a": 1}, {"a": 1.0}),
    ({"a": 0}, {"a": False}),
    ({"a": 1}, {"a": 1, "b": None}),
    ({"a": [1, 2]}, {"a": [2, 1]}),
    ({"a": "x"}, {"a": "X"}),
    ({}, {"a": {}}),
]


@pytest.mark.parametrize(("stored", "wanted"), OTHER)
def test_what_is_equal_for_python_can_be_other_settings(
    stored: dict[str, Any], wanted: dict[str, Any]
) -> None:
    for one, other in ((stored, wanted), (wanted, stored)):
        assert not same_settings("web", one, other)
        for unconfirmed, person in ((True, False), (True, True), (False, True)):
            assert (
                settings_to_write("web", one, other, unconfirmed=unconfirmed, person=person)
                is other
            )
        with pytest.raises(PersonNeeded):
            settings_to_write("web", one, other, unconfirmed=False, person=False)
        found = settings_to_write(
            "web", one, other, unconfirmed=False, person=False, confirmed=True
        )
        assert found is other


def test_the_order_of_the_keys_is_nothing() -> None:
    one, other = {"a": 1, "b": {"c": 1, "d": 2}}, {"b": {"d": 2, "c": 1}, "a": 1}
    for unconfirmed in (True, False):
        for person in (True, False):
            found = settings_to_write("web", one, other, unconfirmed=unconfirmed, person=person)
            assert found is None


# --- the texts ------------------------------------------------------------------------------------

PARSERS: dict[str, Callable[[Any], object]] = {
    "confluence": confluence.parse_config,
    "confluencecloud": confluencecloud.parse_config,
    "files": files.parse,
    "github": github.parse_settings,
    "jira": jira.parse_config,
    "jiracloud": jiracloud.parse_config,
    "web": web.parse_web_config,
}


def test_the_example_of_each_type_is_one_that_the_connector_accepts() -> None:
    assert mcp_write_texts.EXAMPLES.keys() == PARSERS.keys()
    for kind, example in mcp_write_texts.EXAMPLES.items():
        accepted = json.loads(example.replace("console:", "stored_"))
        assert PARSERS[kind](accepted) is not None
    for tool in mcp_write_texts.TOOLS:
        properties = tool.input_schema["properties"]
        if "settings" in properties:
            told = properties["settings"]["description"]
            assert all(example in told for example in mcp_write_texts.EXAMPLES.values())
            assert "console:token" in (tool.description or "")
            assert "Never put a password, a token or any other secret into an argument." in (
                tool.description or ""
            )


def test_each_tool_that_writes_says_its_kind_and_to_look_before_a_repeat() -> None:
    assert len(WRITES) == 5
    texts = {tool.name: tool.description or "" for tool in mcp_texts.TOOLS}
    for name in WRITES:
        text = texts[name]
        if name == "edit_source":  # at once only while nobody has confirmed (M13-25)
            assert "they are replaced at once. Else nothing changes now" in text
        else:
            assert "This is carried out at once, without a person." in text
        assert "After `unavailable`, or a call without an answer, nobody knows" in text
        if name in ("disable_source", "unapprove_source"):  # what it looks like says too little
            assert "or those requests ended: call this again" in text
            assert ("call this once more" in text) is (name == "unapprove_source")
            assert "This also ends every request in the queue or under way that would" in text
            continue
        look = "`list_sources`" if name == "add_source" else "`get_source`"
        assert f"look with {look} before you repeat it" in text
        limited = "At most 10 calls a minute that write" in text
        assert limited is (name != "disable_source")
    assert "It changes nothing." in texts["check_source"]
    assert "does not see whether the connector accepts the settings" in texts["check_source"]
    assert "only a connection test shows that" in texts["check_source"]
    assert "`test_source` once a person has confirmed the settings" in texts["check_source"]
    assert "is changed only once a person has confirmed the change" in texts["edit_source"]
    for said in ("`unconfirmed`", "`review`", "no person has confirmed", "from where", "who will"):
        assert said in texts["get_source"]
    assert "You cannot confirm anything with them" in texts["get_source"]
    assert "`unconfirmed`" in texts["list_sources"]
    for said in ("`last_reconcile`", "`last_reconcile_success_at`"):
        assert said in texts["list_sources"]
    rule = "fails when `last_sync` or `last_reconcile` has an `error_class`"
    assert rule in texts["list_sources"]
