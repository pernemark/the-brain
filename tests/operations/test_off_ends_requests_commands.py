"""Disabling an operator, and the commands that switch off, end the requests
(``docs/work/M13-38.md`` criteria 3 to 7 and 10). The commands run in the process, as the role
``brain_operator``; as processes of their own they are in
``tests/worker/test_off_ends_requests.py``. "Off" is always read back over another connection.
Real PostgreSQL, synthetic data.

Mutations: called only when the identity was on; the second switching off left out; the identity
before the requests in ``enable``, or its state read before its lock; ``enable`` without the
ending; the error swallowed; exit code 4."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core import operator_request_stop as request_stop
from brain.core import operator_requests, service_identities
from brain.operations import identity_commands, onboard_stop
from brain.operations.database_grants_policy import Role
from brain.operations.operator_access import MCP_NAME
from brain.operations.operator_identity import NOT_ENDED_TEXT as NOT_KNOWN_OFF
from brain.worker.onboard import NOT_ENDED_TEXT
from tests.core.operator_request_support import (
    ASKER,
    PERSON,
    everything,
    insert,
    put,
    row,
    update,
)
from tests.operations.database_role_support import RoleSet, granted_database, role_set
from tests.operations.off_support import approved, held, off_and_bound, queue
from tests.operations.onboard_support import Desk, Outcome, clear_settings
from tests.operations.request_tool_support import Gate, requests
from tests.operations.support import OPERATOR, AConn
from tests.operations.test_operator_identity import run
from tests.operations.unconfirmed_support import Held, second_session, until_a_lock
from tests.operations.unconfirmed_support import insert as insert_source

pytestmark = pytest.mark.anyio

# M13-25, amendment of 2026-12-26 (2): no answer says "disabled" then.
IDENTITY_TEXT = NOT_KNOWN_OFF + "\n"


@dataclass
class Stand:
    """The commands as ``brain_operator``, and a connection of the owner beside them."""

    desk: Desk
    owner: AConn
    url: str
    roles: RoleSet

    async def identity(self, *argv: str) -> Outcome:
        return await run(self.desk, *argv)

    async def onboard(self, *argv: str) -> Outcome:
        return await self.desk.run(*argv)

    async def on(self, name: str) -> bool:
        return await service_identities.is_enabled(self.owner, name)

    async def ended(self, *numbers: int) -> list[bool]:
        """Whether each was ended: nobody takes it, and its performer gets a no."""
        found = {
            each.number: each.state
            for each in await operator_requests.list_requests(self.owner, None, None, 100)
        }
        return [found[number] == "lost" for number in numbers]

    async def source(self) -> UUID:
        source_id = await insert_source(self.owner, "wiki", self.desk.type, {}, enabled=True)
        await approved(self.owner, source_id)
        return source_id


@pytest.fixture
async def stand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> AsyncIterator[Stand]:
    clear_settings(monkeypatch)
    with role_set() as roles, granted_database(roles) as url:
        desk = Desk(roles.url(url, Role.OPERATOR), tmp_path, monkeypatch, capsys)
        desk.setting("operator_identities", json.dumps([PERSON, ASKER]))
        async with await AConn.connect(url, autocommit=True) as owner:
            for name in (PERSON, ASKER):
                await service_identities.upsert(owner, name)
            yield Stand(desk, owner, url, roles)


# --- criterion 5: off does not hang on the requests -----------------------------------------------

SOURCE_RIGHTS = {
    "SELECT": (
        *("number", "state", "steps", "source_id", "asked_at", "decided_at"),
        *("started_at", "lease_until"),
    ),
    "UPDATE": ("state", "started_at", "lease_until"),
}
NAME_RIGHTS = {
    "SELECT": (
        *("number", "state", "steps", "asked_by", "decided_by", "asked_at", "decided_at"),
        *("started_at", "lease_until"),
    ),
    "UPDATE": ("state", "started_at", "lease_until"),
}
RIGHTS = sorted(
    {(kind, name) for each in (SOURCE_RIGHTS, NAME_RIGHTS) for kind in each for name in each[kind]}
)


@pytest.mark.parametrize(("kind", "column"), RIGHTS, ids=lambda value: str(value))
async def test_without_one_right_it_is_off_and_says_that_the_requests_are_not_ended(
    stand: Stand, kind: str, column: str
) -> None:
    source_id = await stand.source()
    await queue(stand.owner, source_id)  # without a request to end nothing is written
    await stand.owner.execute(
        f"REVOKE {kind} ({column}) ON operator_requests "
        f"FROM {stand.roles.role(Role.OPERATOR)}".encode()
    )
    about_a_source = column in SOURCE_RIGHTS[kind]
    for command in ("disable", "unbind"):
        found = await stand.onboard(command, "wiki")
        assert found.code == (1 if about_a_source else 0), found.err
        assert (f"{NOT_ENDED_TEXT}\n" in found.err) is about_a_source
        assert "name: wiki" in found.out
    assert await off_and_bound(stand.owner, source_id) == (False, False)
    in_a_name = column in NAME_RIGHTS[kind]
    found = await stand.identity("disable", PERSON)
    assert await stand.on(PERSON) is False
    assert found.out == ("" if in_a_name else "state: disabled\nchanged: true\n")
    assert found.code == (1 if in_a_name else 0), found.err
    assert found.err.endswith(IDENTITY_TEXT.format("InsufficientPrivilege")) is in_a_name


async def test_a_row_that_is_held_and_not_let_go(stand: Stand) -> None:
    """A request of a person's that is under way, with every step."""
    source_id = await stand.source()
    mine = await queue(stand.owner, source_id)
    one, two = mine.enable[0], mine.approve[1]
    both = {
        "disable": ("wiki", (one,), "enabled: false\nchanged: true\n"),
        "unbind": ("wiki", (two,), "name: wiki\nexisted: true\n"),
    }
    for command, (name, numbers, words) in both.items():
        async with held(stand.url, *numbers):
            found = await stand.onboard(command, name)
            on, binding = await off_and_bound(stand.owner, source_id)
            assert (on if command == "disable" else binding) is False
            assert found.code == 1
            assert found.out.endswith(words)
            assert found.err.endswith(f"{NOT_ENDED_TEXT}\n")
            assert await stand.ended(*numbers) == [False]
        again = await stand.onboard(command, name)
        assert (again.code, NOT_ENDED_TEXT in again.err) == (0, False)
        assert await stand.ended(*numbers) == [True]
    async with held(stand.url, mine.test[0]):
        found = await stand.identity("disable", PERSON, "--json")
        assert await stand.on(PERSON) is False
        assert (found.code, found.out) == (1, "")
        assert found.err.endswith(IDENTITY_TEXT.format("QueryCanceled"))
        # And it does not come back while they are left.
        found = await stand.identity("enable", PERSON)
        assert await stand.on(PERSON) is False
        assert (found.code, found.out) == (1, "")
    assert await stand.ended(*mine.test) == [False, False]
    again = await stand.identity("disable", PERSON, "--json")
    assert (again.code, again.json) == (0, {"state": "disabled", "changed": False})
    assert await stand.ended(*mine.test) == [True, True]


@pytest.mark.parametrize("queued", [True, False], ids=["requests", "none"])
@pytest.mark.parametrize("command", ["disable", "unbind", "disable an operator"])
async def test_a_lock_on_the_whole_table(stand: Stand, command: str, queued: bool) -> None:
    """An index is built, or a migration is open: a row can be locked there, and not written. It is
    off while that goes on, and the command says what it could not end."""
    source_id = await stand.source()
    if queued:
        await queue(stand.owner, source_id)
    async with second_session(stand.url) as other, other.transaction(), asyncio.timeout(30):
        await other.execute("LOCK TABLE operator_requests IN SHARE MODE")
        if command == "disable an operator":
            found, words = (
                await stand.identity("disable", PERSON),
                "(QueryCanceled)",
            )
            assert await stand.on(PERSON) is False
            assert (await stand.identity("enable", PERSON)).code == int(queued)
            assert await stand.on(PERSON) is not queued  # not before they are ended
        else:
            found, words = await stand.onboard(command, "wiki"), NOT_ENDED_TEXT
            on, binding = await off_and_bound(stand.owner, source_id)
            assert (on if command == "disable" else binding) is False
        assert (found.code, words in found.err) == (int(queued), queued)


async def test_an_error_of_the_ending(stand: Stand, monkeypatch: pytest.MonkeyPatch) -> None:
    source_id = await stand.source()

    async def broken(*_: object, **__: object) -> Any:
        raise RuntimeError("canary")

    monkeypatch.setattr(request_stop, "hold", broken)
    for command in ("disable", "unbind"):
        found = await stand.onboard(command, "wiki")
        assert (found.code, found.err.endswith(f"{NOT_ENDED_TEXT}\n")) == (1, True)
        assert "canary" not in found.out + found.err
    assert await off_and_bound(stand.owner, source_id) == (False, False)
    found = await stand.identity("disable", PERSON)
    assert (found.code, await stand.on(PERSON)) == (1, False)
    assert found.err.endswith(IDENTITY_TEXT.format("RuntimeError"))
    found = await stand.identity("enable", PERSON)
    assert (found.code, await stand.on(PERSON)) == (1, False)
    found = await stand.identity("disable", "nobody-here")
    assert found.code == 1
    assert found.out == "refused: there is no service identity of this name\n"
    assert found.err.endswith(IDENTITY_TEXT.format("RuntimeError"))


# --- the identity: on, off, unknown ---------------------------------------------------------------


@pytest.mark.parametrize("state", ["on", "off", "unknown"])
async def test_disabling_ends_what_is_done_in_that_name(stand: Stand, state: str) -> None:
    name = "somebody-else" if state == "unknown" else ASKER
    if state == "off":
        await service_identities.set_enabled(stand.owner, name, False)
    mine = [
        await insert(stand.owner, asked_by=name, needs_person=False, performer=each)
        for each in ("console", "worker", "runner")
    ]
    confirmed = await put(stand.owner, "queued", asked_by=name)
    before = await row(stand.owner, confirmed)
    found = await stand.identity("disable", name)
    assert await stand.ended(*mine) == [True] * 3
    assert await row(stand.owner, confirmed) == before
    assert await stand.on(name) is False
    if state == "unknown":
        assert (found.code, found.out) == (
            3,
            "refused: there is no service identity of this name\n",
        )
    else:
        said = "true" if state == "on" else "false"
        assert (found.code, found.out) == (0, f"state: disabled\nchanged: {said}\n")
    ended = [json.loads(line) for line in found.err.splitlines() if "requests ended" in line]
    assert [(each["why"], each["count"]) for each in ended] == [("identity", 3)]
    assert name not in found.err


async def test_it_is_off_before_it_looks_at_the_requests(
    stand: Stand, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step that was past its ``extend`` switches it on again between the two, and holds its
    request. Mutation: the second switching off left out."""
    number = await put(stand.owner, "running")
    real = request_stop.end_or_go_on
    seen: list[bool] = []

    async def between(*arguments: Any, **more: Any) -> Any:
        async with second_session(stand.url) as step:
            seen.append(await service_identities.is_enabled(step, PERSON))
            async with step.transaction():
                assert await operator_requests.extend(step, number, "console")
                await service_identities.set_enabled(step, PERSON, True)
                ending = asyncio.ensure_future(real(*arguments, **more))
                await until_a_lock_of(step)
            return await ending

    monkeypatch.setattr(request_stop, "end_or_go_on", between)
    found = await stand.identity("disable", PERSON)
    assert seen == [False]  # committed before anybody waits for a request
    assert found.code == 0, found.err
    assert await stand.on(PERSON) is False
    assert await stand.ended(number) == [True]


def between_the_two(
    monkeypatch: pytest.MonkeyPatch, act: Callable[[AConn], Coroutine[Any, Any, None]]
) -> None:
    """``act``, with the command's connection, when "off" is committed and nothing else is done."""
    real = request_stop.end_or_go_on

    async def between(conn: AConn, *arguments: Any, **more: Any) -> Any:
        await act(conn)
        return await real(conn, *arguments, **more)

    monkeypatch.setattr(request_stop, "end_or_go_on", between)


async def test_one_that_was_off_and_is_switched_on_between_the_two(
    stand: Stand, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: ``changed`` from the first transaction alone."""
    await service_identities.set_enabled(stand.owner, PERSON, False)

    async def on(_: AConn) -> None:
        await service_identities.set_enabled(stand.owner, PERSON, True)

    between_the_two(monkeypatch, on)
    found = await stand.identity("disable", PERSON)
    assert (found.code, found.out) == (0, "state: disabled\nchanged: true\n")
    assert await stand.on(PERSON) is False


async def test_the_second_switching_off_waits_for_nobody_for_ever(
    stand: Stand, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guide: until it ends with 0, it can be on again. Mutation: no limit there."""
    async with second_session(stand.url) as other, other.transaction():

        async def on_and_held(_: AConn) -> None:
            await service_identities.set_enabled(stand.owner, PERSON, True)
            await other.execute("SELECT 1 FROM service_identities FOR UPDATE")

        with monkeypatch.context() as patched:
            between_the_two(patched, on_and_held)
            async with asyncio.timeout(30):
                found = await stand.identity("disable", PERSON)
    assert found.code == 1
    assert found.err.endswith(IDENTITY_TEXT.format("QueryCanceled"))
    assert await stand.on(PERSON) is True
    assert (await stand.identity("disable", PERSON)).code == 0
    assert await stand.on(PERSON) is False


async def test_the_session_ends_between_the_two(
    stand: Stand, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: only some errors are taken for "not ended"."""
    number = await put(stand.owner, "running")

    async def ended(conn: AConn) -> None:
        await stand.owner.execute(
            "SELECT pg_terminate_backend(%s, 10000)", (conn.info.backend_pid,)
        )

    between_the_two(monkeypatch, ended)
    found = await stand.identity("disable", PERSON)
    assert (found.code, found.out) == (1, "")
    assert "Not known to be off" in found.err
    assert await stand.on(PERSON) is False
    assert await stand.ended(number) == [False]


async def until_a_lock_of(conn: AConn) -> None:
    """As ``until_a_lock``, inside a transaction, which else sees its first look again."""
    async with asyncio.timeout(30):
        while True:
            await conn.execute("SELECT pg_stat_clear_snapshot()")
            cursor = await conn.execute(
                "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                "AND datname = current_database()"
            )
            if await cursor.fetchone() is not None:
                return
            await asyncio.sleep(0.01)


# --- criterion 7: enabling ------------------------------------------------------------------------


async def test_enabling_beside_a_disable_before_its_first_commit(
    stand: Stand, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flag still says "on" for everybody else. Mutations: the state read before the lock; the
    identity locked before the requests."""
    number = await put(stand.owner, "queued")
    stops = Held(monkeypatch, service_identities, "set_enabled")
    disabling = asyncio.create_task(run_apart(stand, "disable"))
    await reached(stops)
    enabling = asyncio.create_task(run_apart(stand, "enable"))
    await until_a_lock(stand.owner)
    second = Gate()
    real = request_stop.end_or_go_on

    async def later(*arguments: Any, **more: Any) -> Any:
        await second(None)  # type: ignore[arg-type]
        return await real(*arguments, **more)

    monkeypatch.setattr(request_stop, "end_or_go_on", later)
    stops.release()
    await enabling
    assert await stand.on(PERSON) is True
    assert await stand.ended(number) == [True]  # by the one that switched it on
    second.go.set()
    await disabling
    assert await stand.on(PERSON) is False


async def reached(stops: Held) -> None:
    async with asyncio.timeout(30):
        while not stops.reached:
            await asyncio.sleep(0.005)


async def run_apart(stand: Stand, command: str) -> dict[str, object]:
    async with second_session(stand.desk.url) as conn:
        if command == "disable":
            return await identity_commands.disable(conn, PERSON)
        return await identity_commands.enable(conn, PERSON, [PERSON])


async def test_enabling_beside_a_disable_after_its_first_commit(
    stand: Stand, monkeypatch: pytest.MonkeyPatch
) -> None:
    number = await put(stand.owner, "running")
    gate, real = Gate(), request_stop.end_or_go_on

    async def later(*arguments: Any, **more: Any) -> Any:
        await gate(None)  # type: ignore[arg-type]
        return await real(*arguments, **more)

    monkeypatch.setattr(request_stop, "end_or_go_on", later)
    disabling = asyncio.create_task(run_apart(stand, "disable"))
    await gate.reached()
    assert await run_apart(stand, "enable") == {"state": "enabled", "changed": True}
    assert await stand.ended(number) == [True]
    gate.go.set()
    await disabling
    assert await stand.on(PERSON) is False


async def test_a_confirmation_that_was_open_while_it_was_disabled(stand: Stand) -> None:
    """Mutation: ``enable`` without the ending."""
    number = await insert(stand.owner)
    async with second_session(stand.url) as person:
        async with person.transaction():
            assert await operator_requests.confirm(person, number, PERSON, None)
            assert (await stand.identity("disable", PERSON)).code == 0
        assert (await row(stand.owner, number))["state"] == "queued"
    found = await stand.identity("enable", PERSON)
    assert (found.code, found.out) == (0, "state: enabled\nchanged: true\n")
    assert await stand.ended(number) == [True]
    assert await operator_requests.take(stand.owner, "console") is None


async def test_enabling_waits_for_a_request_without_the_identity(stand: Stand) -> None:
    """A step that holds its request, and then the identity: the other order is a deadlock."""
    number = await put(stand.owner, "running")
    assert await service_identities.set_enabled(stand.owner, PERSON, False)
    async with second_session(stand.url) as step, step.transaction():
        assert await operator_requests.extend(step, number, "console")
        enabling = asyncio.create_task(run_apart(stand, "enable"))
        await until_a_lock(stand.owner)
        await step.execute("SELECT 1 FROM service_identities FOR UPDATE NOWAIT")
    assert await enabling == {"state": "enabled", "changed": True}
    assert await stand.ended(number) == [True]


async def test_enabling_one_that_is_on_ends_nothing(stand: Stand) -> None:
    for state in ("queued", "running"):
        await put(stand.owner, state)
    before = await everything(stand.owner)
    found = await stand.identity("enable", PERSON, "--json")
    assert (found.code, found.json["changed"]) == (0, False)
    assert await everything(stand.owner) == before


# --- criterion 4: two at once ---------------------------------------------------------------------


async def test_two_names_whose_requests_cross(
    stand: Stand, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both hold their rows before either goes on."""
    numbers = [
        await put(stand.owner, "running", needs_person=person) for person in (True, False) * 2
    ]
    real, holding, go = request_stop.hold, [], asyncio.Event()

    async def together(*arguments: Any, **more: Any) -> Any:
        found = await real(*arguments, **more)
        holding.append(found)
        if len(holding) == 2:
            go.set()
        await go.wait()
        return found

    monkeypatch.setattr(request_stop, "hold", together)
    async with second_session(stand.url) as one, second_session(stand.url) as two:
        async with asyncio.timeout(30):
            await asyncio.gather(
                identity_commands.disable(one, PERSON), identity_commands.disable(two, ASKER)
            )
    assert (await stand.on(PERSON), await stand.on(ASKER)) == (False, False)
    assert await stand.ended(*numbers) == [True] * 4


@pytest.mark.parametrize("first", ["the source", "the name"])
async def test_a_source_beside_the_one_who_confirmed(
    stand: Stand, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """One holds the requests, and the other waits for them with what it has. A deadlock would end
    one of them with an error, which is given back and looked for."""
    source_id = await stand.source()
    numbers = (await queue(stand.owner, source_id)).enable
    gate, real, given = Gate(), request_stop.hold, []

    async def stopping(*arguments: Any, **more: Any) -> Any:
        found = await real(*arguments, **more)
        if not gate.entered.is_set():
            await gate(None)  # type: ignore[arg-type]
        return found

    async def source(conn: AConn) -> None:
        given.append((await onboard_stop.disable(conn, source_id)).requests.error)

    async def name(conn: AConn) -> None:
        await identity_commands.disable(conn, PERSON)  # it raises when it could not end them
        given.append(None)

    acts: list[Callable[[AConn], Coroutine[Any, Any, None]]] = [source, name]
    monkeypatch.setattr(request_stop, "hold", stopping)
    async with second_session(stand.url) as one, second_session(stand.url) as two:
        holds = asyncio.create_task(acts[first == "the name"](one))
        await gate.reached()
        waits = asyncio.create_task(acts[first != "the name"](two))
        await until_a_lock(stand.owner)
        gate.go.set()
        await holds
        await waits
    assert given == [None, None]
    assert (await off_and_bound(stand.owner, source_id))[0] is False
    assert await stand.on(PERSON) is False
    assert await stand.ended(*numbers) == [True, True]


# --- criterion 3: end to end, with what a client can ask for --------------------------------------


async def test_the_client_is_switched_off_and_on_again(bench: Any, desk: Desk) -> None:
    """One test is held in its connector, and one is in the queue. Neither goes on because the
    client may act again."""
    desk.setting("operator_identities", json.dumps([OPERATOR, MCP_NAME]))
    source, other = await bench.add("wiki", {}), await bench.add("other", {})
    gate = Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        works, waits = await rig.ask(source), None
        await gate.reached()
        waits = await rig.ask(other)
        for command in ("disable", "enable"):
            found = await run(desk, command, MCP_NAME)
            assert found.code == 0, found.err
        assert (await rig.get(waits))["state"] == "lost"
        await rig.minute()
        rig.time.go_on(60)
        assert await rig.outcome(works) == ("failed", "stopped", [("unknown", "stopped")])
        assert gate.cancelled == 1
        await rig.idle()
        assert [str(each.id) for each in bench.connector.sources] == [source["id"]]
        gate.go.set()  # the place is free, and the client may ask again
        assert (await rig.outcome(await rig.ask(other)))[0] == "done"


async def test_it_waits_behind_the_test_of_a_person(bench: Any, desk: Desk) -> None:
    desk.setting("operator_identities", json.dumps([OPERATOR, MCP_NAME]))
    source, other = await bench.add("wiki", {}), await bench.add("other", {})
    third, gate = await bench.add("third", {}), Gate()
    bench.connector.hook = gate
    async with requests(bench) as rig:
        page = asyncio.create_task(rig.bench.post(other, "test"))
        await gate.reached()
        taken = await rig.ask(source)
        await rig.time.asleep(300)  # for the place
        waits = await rig.ask(third)
        for command in ("disable", "enable"):
            assert (await run(desk, command, MCP_NAME)).code == 0
        assert (await rig.get(waits))["state"] == "lost"
        gate.go.set()
        assert (await page)["report"]["passed"] is True
        assert await rig.outcome(taken) == ("failed", "stopped", [("not_started", None)])
        await rig.idle()
    assert [str(each.id) for each in bench.connector.sources] == [other["id"]]


# --- criterion 10: quiet --------------------------------------------------------------------------


async def test_a_command_says_nothing_but_the_name_that_was_typed(stand: Stand) -> None:
    source_id = await insert_source(stand.owner, "canary-wiki", stand.desk.type, {}, enabled=True)
    await service_identities.upsert(stand.owner, "canary-name")
    number = await insert(
        stand.owner, source_id=source_id, steps=[{"action": "enable", "note": "canary-step"}]
    )
    decided = "state = 'queued', decided_by = 'canary-name', decided_at = now()"
    await update(stand.owner, number, decided)
    await stand.owner.execute(
        "CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'canary-database %', NEW.steps; END $$"
    )
    await stand.owner.execute(
        "CREATE TRIGGER refused BEFORE UPDATE ON operator_requests "
        "FOR EACH ROW EXECUTE FUNCTION refuse()"
    )
    stand.desk.setting("log_level", "DEBUG")
    for code in (1, 0):
        found = await stand.onboard("disable", "canary-wiki")
        assert (found.code, found.out.count("canary")) == (code, 1), found.err
        assert "canary" not in found.err
        found = await stand.identity("disable", "canary-name")
        assert (found.code, "canary" in found.out + found.err) == (code, False)
        if code:
            await stand.owner.execute("DROP TRIGGER refused ON operator_requests")
    assert await stand.ended(number) == [True]
