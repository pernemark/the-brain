"""``python -m brain.operations.operator_identity`` in the process (``docs/work/M13-7.md`` decision
10, criterion 9): every command against every state of an identity, the races, and usage. The
command against the real console is in ``tests/worker/test_console_process.py``. Real PostgreSQL,
synthetic data."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import service_identities as si
from brain.core.operator_token import OPERATOR_NAME
from brain.operations import identity_commands as commands
from brain.operations import operator_identity
from tests.operations.onboard_support import Desk, Outcome
from tests.operations.support import AConn, source

pytestmark = pytest.mark.anyio
LISTED, OTHER = "operator", "canary-other"
STATES = ("absent", "enabled", "disabled", "principal", "source", "disabled principal")


async def run(desk: Desk, *argv: str) -> Outcome:
    desk.capsys.readouterr()
    try:
        code = await asyncio.to_thread(operator_identity.main, argv)
    except SystemExit as exit_:
        code = int(exit_.code or 0)
    out, err = desk.capsys.readouterr()
    return Outcome(code, out, err)


@pytest.fixture
def listed(desk: Desk) -> Desk:
    desk.setting("operator_identities", f'["{LISTED}"]')
    return desk


async def prepare(conn: AConn, name: str, state: str) -> None:
    if state == "absent":
        return
    await si.upsert(conn, name, description="kept", enabled=not state.startswith("disabled"))
    if state.endswith("principal"):
        await si.set_principals(conn, name, ["fake:group/eng"])
    elif state == "source":
        await si.set_sources(conn, name, [UUID(str(await source(conn, "web", "synthetic")))])


# What each command answers: a refusal's code, or whether it changed the row.
EXPECTED: dict[str, dict[str, str | bool]] = {
    "add": {
        "absent": True,
        "enabled": False,
        "disabled": "disabled",
        "principal": "not_empty",
        "source": "not_empty",
        "disabled principal": "disabled",
    },
    "enable": {
        "absent": "unknown",
        "enabled": False,
        "disabled": True,
        "principal": "not_empty",
        "source": "not_empty",
        "disabled principal": "not_empty",
    },
    "disable": {
        "absent": "unknown",
        "enabled": True,
        "disabled": False,
        "principal": True,
        "source": True,
        "disabled principal": False,
    },
}


@pytest.mark.parametrize("name", [LISTED, OTHER])
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("command", ["add", "enable", "disable"])
async def test_the_table_of_writes(
    listed: Desk, aconn: AConn, command: str, state: str, name: str
) -> None:
    await prepare(aconn, name, state)
    before = await listed.everything()
    expected = EXPECTED[command][state]
    if name == OTHER and command != "disable":
        expected = "not_listed"
    found = await run(listed, command, name, "--json")
    assert OTHER not in found.out + found.err
    after = await listed.everything()
    if isinstance(expected, str):
        assert (found.code, found.json["code"]) == (3, expected)
        assert after == before
        return
    now = "disabled" if command == "disable" else "enabled"
    assert (found.code, found.json) == (0, {"state": now, "changed": expected})
    rows = after.pop("service_identities")
    was = before.pop("service_identities")
    assert after == before  # no principal and no source is ever touched
    assert (rows != was) is expected
    ((enabled, description),) = await listed.rows(
        "SELECT enabled, description FROM service_identities WHERE name = %s", name
    )
    assert enabled is (command != "disable")
    assert description == ("operator" if state == "absent" else "kept")


@pytest.mark.parametrize("name", [LISTED, OTHER])
@pytest.mark.parametrize("state", STATES)
async def test_show(listed: Desk, aconn: AConn, state: str, name: str) -> None:
    await prepare(aconn, name, state)
    before = await listed.everything()
    found = await run(listed, "show", name, "--json")
    assert await listed.everything() == before
    if state == "absent":
        assert (found.code, found.json["code"]) == (3, "unknown")
        return
    assert found.code == 0
    assert found.json == {
        "state": "disabled" if state.startswith("disabled") else "enabled",
        "principals": int(state.endswith("principal")),
        "sources": int(state == "source"),
        "listed": name == LISTED,
    }


async def test_a_name_that_no_identity_can_have_is_unknown(listed: Desk) -> None:
    for command in ("show", "disable"):
        for name in ("Operator", "operator ", "", "canary\x1b[2J"):
            found = await run(listed, command, name)
            assert (found.code, found.out) == (
                3,
                "refused: there is no service identity of this name\n",
            )
            assert "canary" not in found.err


async def test_two_at_once_store_one_row(listed: Desk, aconn: AConn) -> None:
    """Both insert before either commits: the second waits for the first."""
    async with await psycopg.AsyncConnection.connect(listed.url, autocommit=True) as first:
        async with first.transaction():
            assert await si.add(first, LISTED)
            second = asyncio.create_task(run(listed, "add", LISTED, "--json"))
            await waiting(aconn)
        found = await second
    assert (found.code, found.json) == (0, {"state": "enabled", "changed": False})
    assert await listed.rows("SELECT name, enabled FROM service_identities") == [(LISTED, True)]


async def waiting(conn: AConn) -> None:
    """Wait until another session of this database waits for a lock."""
    query = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND wait_event_type = 'Lock'"
    )
    async with asyncio.timeout(15):
        while (await (await conn.execute(query)).fetchone()) == (0,):
            await asyncio.sleep(0.01)


async def test_principals_that_commit_first_stop_the_switch(listed: Desk, aconn: AConn) -> None:
    await prepare(aconn, LISTED, "disabled")
    async with await psycopg.AsyncConnection.connect(listed.url, autocommit=True) as first:
        async with first.transaction():
            await si.set_principals(first, LISTED, ["fake:group/eng"])
            second = asyncio.create_task(run(listed, "enable", LISTED, "--json"))
            await waiting(aconn)
        found = await second
    assert (found.code, found.json["code"]) == (3, "not_empty")
    assert (await si.state(aconn, LISTED)) == si.IdentityState(False, 1, 0)


async def test_a_switch_that_commits_first_holds_and_show_tells(
    listed: Desk, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    await prepare(aconn, LISTED, "disabled")
    later: list[asyncio.Task[Any]] = []
    real = si.set_enabled

    async with await psycopg.AsyncConnection.connect(listed.url, autocommit=True) as other:

        async def slow(conn: AConn, name: str, enabled: bool) -> bool:
            later.append(asyncio.create_task(si.set_principals(other, name, ["fake:group/eng"])))
            await waiting(aconn)
            return await real(conn, name, enabled)

        monkeypatch.setattr(si, "set_enabled", slow)
        async with await psycopg.AsyncConnection.connect(listed.url, autocommit=True) as conn:
            found = await commands.enable(conn, LISTED, [LISTED])
        assert found == {"state": "enabled", "changed": True}
        await later[0]
    shown = (await run(listed, "show", LISTED, "--json")).json
    assert (shown["state"], shown["principals"]) == ("enabled", 1)


def test_the_name_of_the_operator_token_is_the_one_in_the_help() -> None:
    assert OPERATOR_NAME == "operator"
    assert f"signs in as `{OPERATOR_NAME}`" in str(operator_identity.parser().description)


async def test_usage_and_other_errors_repeat_nothing(listed: Desk) -> None:
    for argv in (
        (),
        ("canary",),
        ("add",),
        ("add", "a", "canary"),
        ("add", "--canary", "a"),
        ("add", "a", "--js"),
    ):
        found = await run(listed, *argv)
        assert (found.code, found.out) == (2, ""), argv
        assert "canary" not in found.err
        assert found.err.endswith("invalid arguments; see --help\n")
    helped = await run(listed, "disable", "--help")
    assert helped.code == 0
    assert "cannot be switched on again with this command" in " ".join(helped.out.split())
    listed.setting("database_name", "canary-missing")
    found = await run(listed, "disable", LISTED)
    assert (found.code, found.out) == (1, "")
    assert found.err.endswith("operator_identity: the command failed\n")
    listed.setting("database_port", "canary")
    broken = await run(listed, "disable", LISTED)
    assert broken.code == 1
    assert "canary" not in found.err + broken.err


async def test_text_output_and_the_audit_record(listed: Desk) -> None:
    found = await run(listed, "add", LISTED)
    assert found.out == "state: enabled\nchanged: true\n"
    assert '"msg": "operator identity added"' in found.err
    again = await run(listed, "add", LISTED)
    assert again.out == "state: enabled\nchanged: false\n"
    assert "operator identity added" not in again.err
    shown = await run(listed, "show", LISTED)
    assert shown.out == "state: enabled\nprincipals: 0\nsources: 0\nlisted: true\n"
