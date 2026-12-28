"""Switching off ends the requests that would undo it (``docs/work/M13-38.md`` criteria 1 to 6), by
the console's routes and the client's tools: each way in, against the part of the console that
carries requests out, and with a row that somebody holds. The commands are in
``test_off_ends_requests_commands.py`` and in ``tests/worker/``. "Off" is always read back over
another connection. Real PostgreSQL, synthetic data.

Mutations: called only when the source was on, or had an approval; the requests locked before the
source; off only together with the requests; the error swallowed; no half, or half of the setting;
``unbind`` with the settings."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

import pytest

from brain.core import operator_request_stop as request_stop
from brain.core import operator_requests
from brain.core.operator_request_stop import COMMAND
from brain.operations import onboard_stop, request_steps
from brain.operations.database_grants_policy import Role
from tests.core.operator_request_support import PERSON, TEST, put, row
from tests.operations.database_role_support import granted_database, role_set
from tests.operations.off_support import (
    ENABLE,
    ENDED,
    LEFT,
    Queue,
    approved,
    held,
    off_and_bound,
    queue,
)
from tests.operations.request_tool_support import Gate, Rig, requests, until
from tests.operations.support import UNAVAILABLE_BODY, AConn
from tests.operations.test_console_unreadable import FORMS, spoil
from tests.operations.test_request_performer import confirmed
from tests.operations.unconfirmed_support import insert, second_session, until_a_lock

pytestmark = pytest.mark.anyio

WAYS = ("disable", "unapprove")
FROM = ("on", "off", "draft", "not readable")


async def source_in(bench: Any, state: str, *, approval: bool = True) -> dict[str, Any]:
    source_id = await insert(
        bench.conn,
        "canary-wiki",
        bench.type,
        {"n": 1},
        enabled=state in ("on", "not readable"),
        unconfirmed=state == "draft",
    )
    if approval:
        await approved(bench.conn, source_id)
    source = {"id": str(source_id)}
    if state == "not readable":
        await spoil(bench, source, FORMS["integer"])
    return source


async def switched(rig: Rig, way: str, source: dict[str, Any], *, client: bool) -> int | str:
    """The status of the route, or what the tool says."""
    if client:
        told = await rig.both.call(f"{way}_source", source=source["id"])
        return told.text if told.error else 200
    answer = await rig.bench.send("POST", f"/{source['id']}/{way}", {})
    if answer.status_code == 503:
        assert answer.content == UNAVAILABLE_BODY
    return answer.status_code


def records(caplog: pytest.LogCaptureFixture) -> list[tuple[str, dict[str, Any]]]:
    return [
        (r.getMessage(), getattr(r, "fields", {}))
        for r in caplog.records
        if r.name == request_stop.__name__
    ]


async def undone(found: Queue, way: str) -> None:
    """It is off, or its approval is gone, and only the requests ended that would undo that."""
    on, binding = await off_and_bound(found.conn, found.source_id)
    became = await found.became()
    if way == "disable":
        assert (on, became) == (False, {"enable": ENDED, "approve": LEFT, "test": LEFT})
    else:
        assert (binding, became) == (False, {"enable": LEFT, "approve": ENDED, "test": LEFT})


# --- criterion 2: each way in ---------------------------------------------------------------------


@pytest.mark.parametrize("client", [False, True], ids=["route", "tool"])
@pytest.mark.parametrize("state", FROM)
@pytest.mark.parametrize("way", WAYS)
async def test_the_route_and_the_tool(
    bench: Any, way: str, state: str, client: bool, caplog: pytest.LogCaptureFixture
) -> None:
    source = await source_in(bench, state)
    other = await insert(bench.conn, "other", bench.type, {})
    mine, others = await queue(bench.conn, UUID(source["id"])), await queue(bench.conn, other)
    caplog.set_level(logging.DEBUG)
    async with requests(bench, performs=False) as rig:
        for _ in range(2):  # the second time there is nothing left to do
            answer = await switched(rig, way, source, client=client)
            # The rest of the answer cannot be read; the tool that switches off has none.
            whole = state != "not readable" or (client and way == "disable")
            assert (answer == 200) is whole, answer
            await undone(mine, way)
    assert await others.became() == {"enable": LEFT, "approve": LEFT, "test": LEFT}
    assert records(caplog) == [
        (
            "operator requests ended",
            {"why": "enable" if way == "disable" else way[2:], "source_id": source["id"]}
            | {"count": 2},
        )
    ]


@pytest.mark.parametrize("approval", [True, False])
async def test_an_approval_that_was_not_there(bench: Any, approval: bool) -> None:
    source = await source_in(bench, "on", approval=approval)
    mine = await queue(bench.conn, UUID(source["id"]))
    async with requests(bench, performs=False) as rig:
        assert await switched(rig, "unapprove", source, client=False) == 200
    await undone(mine, "unapprove")


async def test_a_put_of_a_credential_ends_nothing(bench: Any) -> None:
    """It drops an approval that was for other settings; the steps look at the settings."""
    source = await bench.add("wiki", {"token_ref": "console:token"})
    await approved(bench.conn, UUID(source["id"]))
    mine = await queue(bench.conn, UUID(source["id"]))
    await bench.store(await bench.detail(source))
    assert (await off_and_bound(bench.conn, mine.source_id))[1] is False
    assert set((await mine.became()).values()) == {LEFT}


# --- criterion 1 and 9: as the roles that do it ---------------------------------------------------


@pytest.mark.parametrize("role", [Role.OPERATOR, Role.CONSOLE])
async def test_as_each_role(role: Role) -> None:
    with role_set() as roles, granted_database(roles) as url:
        async with (
            await AConn.connect(url, autocommit=True) as owner,
            await AConn.connect(roles.url(url, role), autocommit=True) as conn,
        ):
            source_id = await insert(owner, "wiki", "web", {}, enabled=True)
            await approved(owner, source_id)
            mine = [await queue(owner, source_id, performer=each)
                    for each in ("console", "worker", "runner")]  # fmt: skip
            assert (await onboard_stop.disable(conn, source_id)).requests.count == 6
            assert (await onboard_stop.unbind(conn, source_id)).requests.count == 6
            for each in mine:
                assert (await each.became())["test"] == LEFT
            async with conn.transaction():
                ended = await request_stop.end_or_go_on(
                    conn, request_stop.in_name(PERSON), left=COMMAND
                )
            assert (ended.count, ended.error) == (6, None)
            assert await off_and_bound(owner, source_id) == (False, False)


# --- criterion 4: against the performer -----------------------------------------------------------


@pytest.mark.parametrize("when", ["before its extend", "after its extend"])
async def test_a_request_that_was_taken_just_before(
    bench: Any, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """``take`` has committed: nobody holds the row, and nothing has been done. Or its step holds
    the source: switching off waits for it, and wins."""
    source, gate, connector = await bench.add("wiki", {}), Gate(), Gate()
    bench.connector.hook = connector
    name = "locked_source" if when == "before its extend" else "extend"
    real = getattr(request_steps, name)

    async def stopping(*arguments: Any) -> Any:
        if when == "before its extend":
            await gate(None)  # type: ignore[arg-type]
            return await real(*arguments)
        found = await real(*arguments)
        await gate(None)  # type: ignore[arg-type]
        return found

    monkeypatch.setattr(request_steps, name, stopping)

    async def never(*_: Any) -> Any:
        raise AssertionError("nothing is switched on")

    async with requests(bench) as rig:
        await rig.idle()
        # That step comes with M13-39; until then nothing begins for a request that has one.
        rig.performer._steps.actions = {**rig.performer._steps.actions, "enable": never}
        number = await confirmed(bench, source, TEST, ENABLE)
        rig.time.go_on(30)
        await gate.reached()
        off = asyncio.create_task(switched(rig, "disable", source, client=False))
        if when == "before its extend":
            assert await off == 200
            gate.go.set()
            wanted: Any = ("not_started", None)
        else:
            await until_a_lock(bench.conn)
            gate.go.set()
            assert await off == 200
            await connector.reached()  # what began before goes on until its next look
            await rig.time.asleep(60)
            rig.time.go_on(60)
            wanted = ("unknown", "stopped")
        assert await rig.outcome(number) == ("failed", "stopped", [wanted, ("not_started", None)])
        assert connector.cancelled == (0 if when == "before its extend" else 1)
    assert (await off_and_bound(bench.conn, UUID(source["id"])))[0] is False


async def test_the_source_comes_before_its_requests(bench: Any) -> None:
    """A step that holds the source, and then its request. Mutation: the requests locked first."""
    source = await source_in(bench, "on")
    mine = await queue(bench.conn, UUID(source["id"]))
    async with second_session(bench.url) as step, second_session(bench.url) as conn:
        async with step.transaction():
            await step.execute("SELECT 1 FROM sources FOR UPDATE")
            off = asyncio.create_task(onboard_stop.disable(conn, mine.source_id))
            await until_a_lock(bench.conn)
            # Nobody has the row yet, or this would be a deadlock.
            await step.execute("SELECT 1 FROM operator_requests FOR UPDATE NOWAIT")
            assert await operator_requests.extend(step, mine.enable[1], "console")
        assert (await off).requests.count == 2
    await undone(mine, "disable")


# --- criterion 5: off does not hang on the requests -----------------------------------------------


@pytest.mark.parametrize("client", [False, True], ids=["route", "tool"])
@pytest.mark.parametrize("way", WAYS)
async def test_a_row_that_is_held_and_not_let_go(
    bench: Any, way: str, client: bool, caplog: pytest.LogCaptureFixture
) -> None:
    source = await source_in(bench, "on")
    mine = await queue(bench.conn, UUID(source["id"]))
    numbers = mine.enable if way == "disable" else mine.approve
    async with requests(bench, performs=False) as rig:
        async with held(bench.url, numbers[1]):
            answer = await switched(rig, way, source, client=client)
            assert answer == 503 or "unavailable" in str(answer)
            on, binding = await off_and_bound(bench.conn, mine.source_id)
            assert (on if way == "disable" else binding) is False
            assert set((await mine.became()).values()) == {LEFT}
        assert await switched(rig, way, source, client=client) == 200
    await undone(mine, way)
    messages = [message for message, _ in records(caplog)]
    assert messages[0] == "operator requests not ended"


@pytest.mark.parametrize("client", [False, True], ids=["route", "tool"])
@pytest.mark.parametrize("queued", [True, False], ids=["requests", "none"])
@pytest.mark.parametrize("way", WAYS)
async def test_a_lock_on_the_whole_table(bench: Any, way: str, queued: bool, client: bool) -> None:
    """An index is built, or a migration is open: a row can be locked there, and not written."""
    source = await source_in(bench, "on")
    if queued:
        await queue(bench.conn, UUID(source["id"]))
    async with (
        requests(bench, performs=False, operator_timeout_seconds=4) as rig,
        second_session(bench.url) as other,
        other.transaction(),
    ):
        await other.execute("LOCK TABLE operator_requests IN SHARE MODE")
        answer = await switched(rig, way, source, client=client)
        assert (answer == 503 or "unavailable" in str(answer)) if queued else answer == 200
        on, binding = await off_and_bound(bench.conn, UUID(source["id"]))
        assert (on if way == "disable" else binding) is False


@pytest.mark.parametrize("way", WAYS)
async def test_an_error_of_the_ending(
    bench: Any, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    source = await source_in(bench, "on")
    mine = await queue(bench.conn, UUID(source["id"]))

    async def broken(*_: object, **__: object) -> Any:
        raise RuntimeError("canary")

    async with requests(bench, performs=False) as rig:
        with monkeypatch.context() as patched:
            patched.setattr(request_stop, "hold", broken)
            assert await switched(rig, way, source, client=False) == 503
            on, binding = await off_and_bound(bench.conn, mine.source_id)
            assert (on if way == "disable" else binding) is False
        assert await switched(rig, way, source, client=False) == 200
    await undone(mine, way)


# --- criterion 6: the limit of a request ----------------------------------------------------------


async def test_a_held_row_and_the_shortest_time_of_a_request(bench: Any) -> None:
    source = await source_in(bench, "on")
    mine = await queue(bench.conn, UUID(source["id"]))
    async with requests(bench, performs=False, operator_timeout_seconds=1) as rig:
        async with held(bench.url, mine.enable[0]):
            assert await switched(rig, "disable", source, client=False) == 503
            assert (await off_and_bound(bench.conn, mine.source_id))[0] is False
        assert await switched(rig, "disable", source, client=False) == 200
    await undone(mine, "disable")


async def test_the_source_was_held_for_most_of_the_time(bench: Any) -> None:
    """What is left counts, and not the setting: with half of its 4 seconds, or all of what is left,
    the time of the request would end before the commit."""
    source = await source_in(bench, "on")
    mine = await queue(bench.conn, UUID(source["id"]))
    loop = asyncio.get_running_loop()
    async with (
        requests(bench, performs=False, operator_timeout_seconds=4) as rig,
        held(bench.url, mine.enable[0]),
        second_session(bench.url) as holder,
    ):
        began = loop.time()
        async with holder.transaction():
            await holder.execute("SELECT 1 FROM sources FOR UPDATE")
            off = asyncio.create_task(switched(rig, "disable", source, client=False))
            await until_a_lock(bench.conn)
            await asyncio.sleep(began + 2.5 - loop.time())
        assert await off == 503
        assert (await off_and_bound(bench.conn, mine.source_id))[0] is False


# --- criterion 3: with what a client can ask for --------------------------------------------------


async def test_a_source_that_is_off_does_not_end_a_test(bench: Any) -> None:
    """The guide says so: a connection test that a client asked for goes on, also when its approval
    is taken away or it is edited, with what it began with."""
    source, gate = await bench.add("wiki", {"base_url": "https://old.example.org"}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await gate.reached()
        for way in WAYS:
            assert await switched(rig, way, source, client=True) == 200
        await bench.edited(await bench.detail(source), {"base_url": "https://new.example.org"})
        await bench.ok("DELETE", f"/{source['id']}")
        await rig.minute()
        rig.time.go_on(60)
        await until(lambda: rig.time.sleeping(60))
        assert gate.cancelled == 0
        gate.go.set()
        assert await rig.outcome(number) == ("done", None, [("done", None)])
    (used,) = bench.connector.sources
    assert used.config == {"base_url": "https://old.example.org"}


# --- criterion 10: quiet --------------------------------------------------------------------------


async def test_nothing_of_a_source_a_step_or_the_database_is_logged(
    bench: Any, caplog: pytest.LogCaptureFixture
) -> None:
    source = await source_in(bench, "on")
    step = {"action": "enable", "note": "canary-step"}
    number = await put(bench.conn, "queued", steps=[step], source_id=UUID(source["id"]))
    await bench.conn.execute(
        "CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'canary-database %', NEW.steps; END $$"
    )
    await bench.conn.execute(
        "CREATE TRIGGER refused BEFORE UPDATE ON operator_requests "
        "FOR EACH ROW EXECUTE FUNCTION refuse()"
    )
    caplog.set_level(logging.DEBUG)
    async with requests(bench, performs=False) as rig:
        caplog.clear()
        assert await switched(rig, "disable", source, client=False) == 503
        await bench.conn.execute("DROP TRIGGER refused ON operator_requests")
        assert await switched(rig, "disable", source, client=False) == 200
    assert (await row(bench.conn, number))["state"] == "running"
    assert [message for message, _ in records(caplog)] == [
        "operator requests not ended",
        "operator requests ended",
    ]
    said = [
        r.getMessage() + str(r.__dict__.get("fields")) + str(r.exc_info) for r in caplog.records
    ]
    assert "canary" not in "\n".join(said)
