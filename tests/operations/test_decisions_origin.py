"""A saved file of decisions says which database it was made from, on real PostgreSQL
(``docs/work/M12-97.md`` criteria 1, 4 and 6): the rows of the work file's table that need no second
server, and servers that do not answer every question. The others are in
``scripts/dev/smoke-decisions-origin.sh``, and every row is in ``test_decisions_origin_calc.py``.

Mutation, red: the savepoint of a question left out.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.core.catalog import sources
from brain.core.migrate import upgrade
from brain.operations.database_grants_policy import Role
from brain.operations.decisions_origin_calc import CANNOT_TELL, MAY_COUNT, SHOWS_NOTHING
from brain.testing.postgres import MIGRATIONS
from tests.operations.database_role_support import RoleSet, granted_database, role_set
from tests.operations.decisions_support import backup_of, run, saved, told
from tests.operations.onboard_support import Desk, clear_settings

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]

RECOVERY = "pg_is_in_recovery()"
ASKED = {
    RECOVERY: {"in_recovery", "timeline"},
    "pg_walfile_name(pg_lsn)": {"timeline"},
    "pg_current_wal_insert_lsn()": {"timeline"},
    "pg_control_system()": {"system_identifier"},
    "pg_postmaster_start_time()": {"server_started_at"},
}
"""Each function that ``save`` asks, and what the file does not say without it."""
RESULTS = {
    RECOVERY: "boolean",
    "pg_walfile_name(pg_lsn)": "text",
    "pg_current_wal_insert_lsn()": "pg_lsn",
    "pg_control_system()": "TABLE (system_identifier bigint)",
    "pg_postmaster_start_time()": "timestamptz",
}
CASES = [*([name] for name in ASKED), list(ASKED)]


def made_of(file: Path) -> dict[str, Any]:
    found = json.loads(file.read_text())["made"]
    assert isinstance(found, dict)
    return found


async def word(desk: Desk, file: Path, url: str | None = None) -> str:
    found = await run(desk, "compare", str(file), url=url)
    assert found.code in (0, 4), found.err
    return told(found)[0]


# --- what came back, without a server of its own --------------------------------------------------


async def test_a_new_database_of_the_same_server(desk: Desk) -> None:
    async with await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as conn:
        await sources.upsert(conn, name="wiki", connector_type="web")
    old = await saved(desk)
    with backup_of(desk.url) as older:
        assert await word(desk, old, older) == MAY_COUNT
        daily = await saved(desk, "daily.json", url=older)
        assert await word(desk, daily, older) == SHOWS_NOTHING
        assert await word(desk, daily) == MAY_COUNT
        assert await word(desk, old) == SHOWS_NOTHING


async def test_the_same_database_with_new_tables(desk: Desk, aconn: AConn) -> None:
    """What ``pg_restore --clean`` does."""
    await sources.upsert(aconn, name="wiki", connector_type="web")
    old = await saved(desk)
    await aconn.execute("DROP SCHEMA public CASCADE")
    await aconn.execute("CREATE SCHEMA public")
    await asyncio.to_thread(upgrade, MIGRATIONS, desk.url)
    assert await word(desk, old) == MAY_COUNT
    assert await word(desk, await saved(desk, "daily.json")) == SHOWS_NOTHING


async def test_the_data_alone_after_a_truncate(desk: Desk, aconn: AConn) -> None:
    await sources.upsert(aconn, name="wiki", connector_type="web")
    old = await saved(desk)
    await aconn.execute("CREATE TEMPORARY TABLE kept AS TABLE sources")
    await aconn.execute("TRUNCATE sources CASCADE")
    await aconn.execute("INSERT INTO sources SELECT * FROM kept")
    found = await run(desk, "compare", str(old))
    assert (found.code, told(found)) == (0, (CANNOT_TELL, []))
    assert await word(desk, await saved(desk, "daily.json")) == SHOWS_NOTHING


async def test_a_file_of_the_release_before(desk: Desk) -> None:
    old = await saved(desk)
    payload = json.loads(old.read_text())
    del payload["made"]
    old.write_text(json.dumps(payload))
    found = await run(desk, "compare", str(old))
    assert (found.code, told(found)) == (0, (CANNOT_TELL, []))
    assert "\tmade: -\t" in found.out


# --- a server that does not answer ----------------------------------------------------------------


@pytest.fixture
def granted() -> Iterator[tuple[RoleSet, str]]:
    with role_set() as roles, granted_database(roles) as url:
        yield roles, url


async def not_said(desk: Desk, before: Path, functions: list[str]) -> None:
    """The values of these functions are null, all others are as they were, and both commands work;
    neither file says anything about the other."""
    without = set().union(*(ASKED[name] for name in functions))
    after = await saved(desk, "after.json")
    was, now = made_of(before), made_of(after)
    assert {key for key, value in now.items() if value is None} == without
    assert {key for key in was if was[key] != now[key]} == without | {"at"}
    assert await word(desk, before) == CANNOT_TELL
    assert await word(desk, after) == CANNOT_TELL
    texts = [json.loads(path.read_text()) for path in (before, after)]
    assert len({json.dumps({**text, "made": None}) for text in texts}) == 1


@pytest.mark.parametrize("functions", CASES)
async def test_a_login_without_the_right_to_a_function(
    granted: tuple[RoleSet, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    functions: list[str],
) -> None:
    """Criterion 4, as ``brain_operator``, which has every value before."""
    roles, url = granted
    clear_settings(monkeypatch)
    operator = Desk(roles.url(url, Role.OPERATOR), tmp_path, monkeypatch, capsys)
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as owner:
        await sources.upsert(owner, name="wiki", connector_type="web")
        before = await saved(operator)
        assert None not in made_of(before).values()
        assert await word(operator, before) == SHOWS_NOTHING
        for name in functions:
            await owner.execute(
                f"REVOKE EXECUTE ON FUNCTION pg_catalog.{name} FROM PUBLIC".encode()
            )
    await not_said(operator, before, functions)


async def replace_function(conn: AConn, name: str, body: str) -> None:
    """Another function in the place of one of the server's, in this database only."""
    result = RESULTS[name]
    await conn.execute(
        f"ALTER FUNCTION pg_catalog.{name} RENAME TO its_{name.partition('(')[0]}".encode()
    )
    await conn.execute(
        f"CREATE FUNCTION pg_catalog.{name} RETURNS {result} LANGUAGE plpgsql AS "
        f"$$ BEGIN {body} END $$".encode()
    )


@pytest.mark.parametrize("functions", CASES)
async def test_a_function_that_raises(desk: Desk, aconn: AConn, functions: list[str]) -> None:
    """As on a platform that has no such function to offer."""
    await sources.upsert(aconn, name="wiki", connector_type="web")
    before = await saved(desk)
    for name in functions:
        await replace_function(aconn, name, "RAISE EXCEPTION 'not here';")
    await not_said(desk, before, functions)


@pytest.mark.parametrize(("name", "timeline"), [("0000000A", 10), ("0000001F", 31)])
async def test_the_timeline_in_the_name_of_a_wal_file_is_hexadecimal(
    desk: Desk, aconn: AConn, name: str, timeline: int
) -> None:
    returned = f"RETURN '{name}0000000100000001';"
    await replace_function(aconn, "pg_walfile_name(pg_lsn)", returned)
    assert made_of(await saved(desk))["timeline"] == timeline


@pytest.mark.parametrize("name", ASKED)
async def test_a_connection_that_ends_at_a_question_is_a_failure(
    desk: Desk, aconn: AConn, name: str
) -> None:
    before = await saved(desk)
    ends = "PERFORM pg_terminate_backend(pg_backend_pid());"
    await replace_function(aconn, name, ends)
    for command in (("save",), ("compare", str(before))):
        found = await run(desk, *command)
        assert (found.code, found.out) == (1, ""), command
        assert found.err.endswith("decisions: the command failed\n")
