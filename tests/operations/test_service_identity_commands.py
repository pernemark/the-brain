"""The commands for the service identities that read content (``docs/work/M12-85.md``), run in the
process as the role ``brain_operator``. "What it may read" is asked of ``service_identities.load``,
which the read API's run identity uses, and once through that run identity. Real PostgreSQL,
synthetic data.

Mutations: ``add`` stores it switched on; ``enable`` without the comparison of the digest; the
refusal of an operator's name removed; an empty set keeps the old one; a removed source taken;
``disable`` or a narrowing set leaves a queued request that gives it back."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core import operator_requests
from brain.core import service_identities as si
from brain.core.service_identity_held import held
from brain.operations import database_roles, service_identity
from brain.operations.database_grants_policy import Role
from brain.operations.operator_access import MCP_NAME
from tests.api import run_support
from tests.core.operator_request_support import put
from tests.operations.database_role_support import granted_database, role_set
from tests.operations.onboard_support import Desk, Outcome, clear_settings
from tests.operations.support import AConn
from tests.operations.unconfirmed_support import insert as insert_source
from tests.operations.unconfirmed_support import second_session, until_a_lock

pytestmark = pytest.mark.anyio

LISTED = "person-operator"
NAME = "agent-runner"
CANARY = "canary-7f3a"
ENG = "fake:group/eng"
OPS = "fake:group/ops"


@dataclass
class Stand:
    desk: Desk
    owner: AConn
    url: str
    prefix: str

    async def run(self, *argv: str) -> Outcome:
        self.desk.capsys.readouterr()
        try:
            code = await asyncio.to_thread(service_identity.main, argv)
        except SystemExit as exit_:
            code = int(exit_.code or 0)
        out, err = self.desk.capsys.readouterr()
        return Outcome(code, out, err)

    async def ok(self, *argv: str) -> Any:
        found = await self.run(*argv, "--json")
        assert found.code == 0, found.err + found.out
        return json.loads(found.out)

    async def refused(self, code: str, *argv: str) -> None:
        before = await self.stored()
        found = await self.run(*argv, "--json")
        assert (found.code, json.loads(found.out)["code"]) == (3, code), found.out + found.err
        assert CANARY not in found.out + found.err
        assert await self.stored() == before

    async def stored(self) -> list[Any]:
        return await si.every(self.owner)

    async def source(self, name: str, *, enabled: bool = True) -> UUID:
        return await insert_source(self.owner, name, self.desk.type, {}, enabled=enabled)

    async def digest(self, name: str = NAME) -> str:
        found = await held(self.owner, name)
        assert found is not None
        return found.digest

    async def run_reads(self, name: str = NAME) -> tuple[int, set[str]]:
        """A request with its token to the read API's run identity: the status, and the sources."""
        harness = run_support.build(self.url)
        answer = await harness.get(harness.service_token(name))
        found = answer.json() if answer.status_code == 200 else {"sources": []}
        return answer.status_code, set(found["sources"])

    async def reads(self, name: str = NAME) -> tuple[set[str], set[UUID]] | None:
        """What a run of it may read now; None when it may not run."""
        try:
            found = await si.load(self.owner, name)
        except si.UnknownServiceIdentity:
            return None
        return {each.value for each in found.principals}, set(found.sources)


@pytest.fixture
async def stand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> AsyncIterator[Stand]:
    clear_settings(monkeypatch)
    with role_set() as roles, granted_database(roles) as url:
        desk = Desk(roles.url(url, Role.OPERATOR), tmp_path, monkeypatch, capsys)
        desk.setting("operator_identities", json.dumps([LISTED]))
        async with await AConn.connect(url, autocommit=True) as owner:
            yield Stand(desk, owner, url, roles.prefix)


async def test_from_nothing_to_reading_and_back(stand: Stand) -> None:
    wiki, docs = await stand.source("wiki"), await stand.source("docs", enabled=False)
    added = await stand.run("add", NAME)
    assert (added.code, "state: disabled" in added.out) == (0, True), added.err
    assert "a line for it" in added.out
    assert await stand.reads() is None
    assert await stand.ok("add", NAME) == {"state": "disabled", "changed": False}
    found = await stand.ok("set-sources", NAME, "--source", "wiki", "--source", "docs")
    assert (found["added"], found["removed"]) == (["docs", "wiki"], [])
    await stand.ok("set-principals", NAME, "--principal", ENG, "--principal", OPS)
    shown = await stand.ok("show", NAME)
    assert shown["principals"] == [ENG, OPS]
    assert shown["sources"] == [{"name": "docs", "state": "off"}, {"name": "wiki", "state": "on"}]
    assert await stand.reads() is None
    on = await stand.ok("enable", NAME, "--expected", shown["digest"])
    assert (on["changed"], on["principals"], on["sources"]) == (
        True,
        shown["principals"],
        shown["sources"],
    )
    assert await stand.reads() == ({ENG, OPS}, {wiki, docs})
    assert await stand.run_reads() == (200, {str(wiki)})  # ``docs`` is off

    found = await stand.ok("set-sources", NAME, "--source", "wiki")
    assert (found["removed"], found["added"]) == (["docs"], [])
    await stand.ok("set-principals", NAME)  # none given means none
    assert await stand.reads() == (set(), {wiki})
    assert await stand.run_reads() == (200, {str(wiki)})
    await stand.ok("set-sources", NAME)
    assert await stand.reads() == (set(), set())
    assert (await stand.run_reads())[1] == set()
    assert await stand.ok("disable", NAME) == {"state": "disabled", "changed": True}
    assert await stand.reads() is None
    assert (await stand.run_reads())[0] != 200
    listed = (await stand.ok("list"))["identities"]
    assert listed == [
        {"name": NAME, "state": "disabled", "principals": 0, "sources": 0, "operator": False}
    ]


@pytest.mark.parametrize("name", [LISTED, "operator", MCP_NAME])
async def test_an_operator_s_name_is_given_nothing(stand: Stand, name: str) -> None:
    await stand.source("wiki")
    await si.upsert(stand.owner, name, enabled=False)
    for argv in (
        ("add", name),
        ("enable", name, "--expected", await stand.digest(name)),
        ("disable", name),
        ("set-sources", name, "--source", "wiki"),
        ("set-principals", name, "--principal", ENG),
    ):
        await stand.refused("operator", *argv)
    assert (await stand.ok("show", name))["operator"] is True
    assert (await stand.ok("list"))["identities"][0]["operator"] is True


@pytest.mark.parametrize(
    ("state", "answer"),
    [("off", "changed_false"), ("off_filled", "exists"), ("on", "exists"), ("on_filled", "exists")],
)
async def test_add_over_one_that_is_there(stand: Stand, state: str, answer: str) -> None:
    await si.upsert(stand.owner, NAME, enabled=state.startswith("on"))
    if state.endswith("filled"):
        await si.set_principals(stand.owner, NAME, [ENG])
    if answer == "exists":
        await stand.refused("exists", "add", NAME)
    else:
        assert await stand.ok("add", NAME) == {"state": "disabled", "changed": False}


# Criterion 1: each command against each state. state -> (enabled, filled); None: not stored.
STATES: dict[str, tuple[bool, bool] | None] = {
    "absent": None,
    "off_empty": (False, False),
    "off_filled": (False, True),
    "on_empty": (True, False),
    "on_filled": (True, True),
    "listed": (False, False),
}
# The answer of each command, in the order of STATES: "ok", or the code of the refusal.
TABLE: dict[str, tuple[str, str, str, str, str, str]] = {
    "list": ("ok", "ok", "ok", "ok", "ok", "ok"),
    "show": ("unknown", "ok", "ok", "ok", "ok", "ok"),
    "add": ("ok", "ok", "exists", "exists", "exists", "operator"),
    "disable": ("unknown", "ok", "ok", "ok", "ok", "operator"),
    "enable": ("unknown", "ok", "ok", "ok", "ok", "operator"),
    "set-sources": ("unknown", "ok", "ok", "ok", "ok", "operator"),
    "set-principals": ("unknown", "ok", "ok", "ok", "ok", "operator"),
}


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("command", TABLE)
async def test_each_command_against_each_state(stand: Stand, command: str, state: str) -> None:
    wiki, docs = await stand.source("wiki"), await stand.source("docs")
    name = LISTED if state == "listed" else NAME
    made = STATES[state]
    enabled, principals, sources = False, set[str](), set[UUID]()
    if made is not None:
        enabled = made[0]
        await si.upsert(stand.owner, name, enabled=enabled)
        if made[1]:
            principals, sources = {ENG}, {wiki}
            await si.set_principals(stand.owner, name, sorted(principals))
            await si.set_sources(stand.owner, name, sorted(sources))
    argv = [command] if command == "list" else [command, name]
    if command == "enable":
        argv += ["--expected", "0" * 64 if made is None else await stand.digest(name)]
    argv += {"set-sources": ["--source", "docs"], "set-principals": ["--principal", OPS]}.get(
        command, []
    )
    answer = TABLE[command][list(STATES).index(state)]
    if answer != "ok":
        await stand.refused(answer, *argv)
        return
    await stand.ok(*argv)
    stored = made is not None or command == "add"
    enabled = {"enable": True, "disable": False}.get(command, enabled)
    sources = {docs} if command == "set-sources" else sources
    principals = {OPS} if command == "set-principals" else principals
    found = await held(stand.owner, name)
    assert (found is not None) == stored
    if found is not None:
        assert (found.enabled, set(found.principals), set(found.sources)) == (
            enabled,
            principals,
            sources,
        )


async def test_what_is_refused(stand: Stand) -> None:
    wiki = await stand.source("wiki")
    await stand.source("gone")
    await stand.owner.execute(
        "UPDATE sources SET removed_at = now(), enabled = false WHERE name = 'gone'"
    )
    for argv in (
        ("show", NAME),
        ("disable", NAME),
        ("enable", NAME, "--expected", "0" * 64),
        ("set-sources", NAME),
        ("set-principals", NAME),
    ):
        await stand.refused("unknown", *argv)
    await stand.ok("add", NAME)
    await stand.ok("set-sources", NAME, "--source", "wiki")
    await stand.refused("no_source", "set-sources", NAME, "--source", CANARY)
    await stand.refused("removed", "set-sources", NAME, "--source", "wiki", "--source", "gone")
    for bad in (CANARY, "public", "service:name/other", "user:email/a@example.org"):
        await stand.refused("invalid", "set-principals", NAME, "--principal", bad)
    await stand.refused("invalid", "add", CANARY.upper())
    await stand.refused("changed", "enable", NAME, "--expected", CANARY)
    found = await held(stand.owner, NAME)
    assert found is not None
    assert (found.enabled, found.sources) == (False, frozenset({wiki}))


async def test_enable_waits_for_a_change_and_then_refuses_it(stand: Stand) -> None:
    """The digest is compared under the lock of the identity."""
    await stand.source("wiki")
    await stand.ok("add", NAME)
    looked_at = await stand.digest()
    async with second_session(stand.url) as other, other.transaction():
        await other.execute("SELECT 1 FROM service_identities WHERE name = %s FOR UPDATE", (NAME,))
        running = asyncio.create_task(stand.run("enable", NAME, "--expected", looked_at))
        await until_a_lock(stand.owner)
        await other.execute(
            "INSERT INTO service_identity_principals (name, principal) VALUES (%s, %s)",
            (NAME, ENG),
        )
    found = await running
    assert (found.code, "run `show` again" in found.out) == (3, True), found.out + found.err
    assert await stand.reads() is None


@pytest.mark.parametrize("command", ["disable", "set-sources", "set-principals"])
async def test_what_takes_away_ends_the_requests_that_would_give_it_back(
    stand: Stand, command: str
) -> None:
    await stand.source("wiki")
    await stand.ok("add", NAME)
    await stand.ok("set-sources", NAME, "--source", "wiki")
    await stand.ok("set-principals", NAME, "--principal", ENG)
    digest = await stand.digest()
    steps = [
        {"action": "identity_enable", "name": NAME, "expected_digest": digest},
        {"action": "identity_set_sources", "name": NAME, "expected_digest": digest, "sources": []},
    ]
    numbers = [await put(stand.owner, "queued", steps=[step]) for step in steps]
    other = {"action": "identity_enable", "name": "somebody-else", "expected_digest": digest}
    kept = await put(stand.owner, "queued", steps=[other])
    if command == "disable":
        await stand.ok("enable", NAME, "--expected", digest)
    await stand.ok(command, NAME)
    found = await operator_requests.list_requests(stand.owner, None, None, 100)
    states = {each.number: each.state for each in found}
    assert states == {**dict.fromkeys(numbers, "lost"), kept: "queued"}


@pytest.mark.parametrize(
    "command",
    [("set-sources", "--source", "docs"), ("set-principals", "--principal", OPS)],
    ids=["sources", "principals"],
)
async def test_a_set_that_gives_and_takes_away_ends_those_requests(
    stand: Stand, command: tuple[str, str, str]
) -> None:
    await stand.source("wiki")
    await stand.source("docs")
    await stand.ok("add", NAME)
    await stand.ok("set-sources", NAME, "--source", "wiki")
    await stand.ok("set-principals", NAME, "--principal", ENG)
    step = {"action": "identity_enable", "name": NAME, "expected_digest": await stand.digest()}
    number = await put(stand.owner, "queued", steps=[step])
    name, *values = command
    found = await stand.ok(name, NAME, *values)
    assert (len(found["added"]), len(found["removed"])) == (1, 1)
    listed = await operator_requests.list_requests(stand.owner, None, None, 100)
    assert {each.number: each.state for each in listed} == {number: "lost"}


async def test_the_role_has_what_the_commands_need_and_no_more(stand: Stand) -> None:
    assert database_roles.execute("check", stand.prefix, conninfo=stand.url) == []
