"""How large a set of a reading identity may be over MCP (``docs/work/M13-42.md``): as large as the
step that holds it, and a larger one is ``too_large``, never ``invalid``. Real PostgreSQL through
``POST /mcp``, the command in the process, synthetic data.

Mutations: a bound of 256 in the schema, or in the policy; ``invalid`` for a step that is too
large; the size looked at after the comparison with the identity."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core import service_identities as si
from brain.core.operator_requests import MAX_STEPS_BYTES
from brain.operations import service_identity
from tests.operations.confirmed_support import NAMES
from tests.operations.console_write_support import Bench, make_bench
from tests.operations.onboard_support import Desk
from tests.operations.request_tool_support import Rig, requests
from tests.operations.support import AConn
from tests.operations.test_service_identity_requests import NAME, digest, done, waiting
from tests.operations.unconfirmed_support import insert as insert_source

pytestmark = pytest.mark.anyio

SOURCES, PRINCIPALS = "sources", "principals"
KINDS = (SOURCES, PRINCIPALS)
TOOLS = {SOURCES: "set_identity_sources", PRINCIPALS: "set_identity_principals"}
# A principal as long as in the example of the tools' text (the longest that there is has
# `principals.MAX_LENGTH`), and a source name that is near the longest.
WIDTHS = {SOURCES: 2000, PRINCIPALS: 40}


@pytest.fixture
async def bench(desk: Desk, db_url: str, aconn: AConn, tmp_path: Path) -> Bench:
    """The console beside the command, on one database."""
    base = tmp_path / "console"
    base.mkdir()
    return await make_bench(db_url, aconn, base)


@pytest.fixture
async def rig(bench: Bench) -> AsyncIterator[Rig]:
    async with requests(bench, operator_identities=NAMES) as made:
        yield made


async def command(*argv: str) -> int:
    try:
        return await asyncio.to_thread(service_identity.main, argv)
    except SystemExit as exit_:
        return int(exit_.code or 0)


def options(kind: str, values: Sequence[str]) -> list[str]:
    option = "--source" if kind == SOURCES else "--principal"
    return [part for value in values for part in (option, value)]


def named(kind: str, number: int, width: int = 0) -> str:
    start = f"s{number:05d}-" if kind == SOURCES else f"fake:group/{number:05d}-"
    return start + "x" * max(0, (width or WIDTHS[kind]) - len(start))


async def made(rig: Rig, kind: str, names: Sequence[str]) -> None:
    """So that a set may name them: the sources have to be there."""
    if kind == SOURCES:
        for name in names:
            await insert_source(rig.bench.conn, name, rig.bench.type, {}, enabled=True)


async def holds(rig: Rig, kind: str, names: Sequence[str]) -> None:
    """The identity holds exactly ``names``, by the core."""
    await si.upsert(rig.bench.conn, NAME)
    if kind == PRINCIPALS:
        await si.set_principals(rig.bench.conn, NAME, list(names))
    else:
        rows = await rig.bench.rows("SELECT id FROM sources WHERE name = ANY(%s)", list(names))
        await si.set_sources(rig.bench.conn, NAME, [UUID(str(row[0])) for row in rows])


async def held_names(rig: Rig, kind: str, name: str = NAME) -> set[str]:
    query = (
        "SELECT principal FROM service_identity_principals WHERE name = %s"
        if kind == PRINCIPALS
        else "SELECT s.name FROM service_identity_sources AS r JOIN sources AS s "
        "ON s.id = r.source_id WHERE r.name = %s"
    )
    return {str(row[0]) for row in await rig.bench.rows(query, name)}


def step_bytes(kind: str, names: Sequence[str]) -> int:
    """The step as a request stores it and the table counts it."""
    step = {
        "action": f"identity_set_{kind}",
        "name": NAME,
        "expected_digest": "0" * 64,
        kind: list(names),
    }
    return len(json.dumps([step], ensure_ascii=False).encode())


def filling(kind: str, size: int) -> list[str]:
    """Names whose step has exactly ``size`` bytes."""
    width = WIDTHS[kind]
    names: list[str] = []
    while step_bytes(kind, names) + 2 * (width + 4) <= size:
        names.append(named(kind, len(names)))
    # The last two share the rest; each costs its length, two quotes, a comma and a space.
    rest = size - step_bytes(kind, names) - 8
    names.append(named(kind, len(names), rest // 2))
    names.append(named(kind, len(names), rest - rest // 2))
    assert step_bytes(kind, names) == size
    return names


async def set_to(rig: Rig, kind: str, names: Sequence[str]) -> dict[str, Any]:
    return {"name": NAME, "expected_digest": await digest(rig), kind: list(names)}


async def too_large(rig: Rig, kind: str, arguments: dict[str, Any], names: Sequence[str]) -> None:
    before = await rig.bench.everything()
    told = await rig.both.call(TOOLS[kind], **arguments)
    assert told.error
    error = json.loads(told.text)["error"]
    assert (error["code"], error["field"]) == ("too_large", kind), told.text
    assert "python -m brain.operations.service_identity" in error["message"]
    assert [name for name in names if name in told.text] == []
    assert await rig.bench.everything() == before


@pytest.mark.parametrize("kind", KINDS)
async def test_what_the_command_set_is_narrowed_at_once_over_mcp(rig: Rig, kind: str) -> None:
    names = [named(kind, number, 24) for number in range(300)]
    await made(rig, kind, names)
    assert await command("add", NAME) == 0
    assert await command(f"set-{kind}", NAME, *options(kind, names)) == 0
    assert await held_names(rig, kind) == set(names)
    narrowed = await rig.both.ok(TOOLS[kind], **await set_to(rig, kind, names[1:]))
    assert (narrowed["removed"], narrowed[kind if kind == PRINCIPALS else "name"]) == (
        1,
        299 if kind == PRINCIPALS else NAME,
    )
    assert await held_names(rig, kind) == set(names[1:])
    assert await rig.rows() == 0


@pytest.mark.parametrize("kind", KINDS)
async def test_one_new_among_301_waits_for_a_person(rig: Rig, kind: str) -> None:
    names = [named(kind, number, 24) for number in range(301)]
    await made(rig, kind, names)
    await holds(rig, kind, names[:300])
    number = await waiting(rig, TOOLS[kind], **await set_to(rig, kind, names))
    assert await held_names(rig, kind) == set(names[:300])
    seen = await done(rig, number)
    assert seen["proposed"]["reading"]["adds"][kind] == [names[300]]
    assert await held_names(rig, kind) == set(names)


@pytest.mark.parametrize("kind", KINDS)
async def test_a_set_at_the_bound_goes_through_on_both_ways(rig: Rig, kind: str) -> None:
    names = filling(kind, MAX_STEPS_BYTES)
    extra = named(kind, 99_999, 24)
    await made(rig, kind, [*names, extra])
    await holds(rig, kind, [*names, extra])
    narrowed = await rig.both.ok(TOOLS[kind], **await set_to(rig, kind, names))
    assert narrowed["removed"] == 1
    assert await held_names(rig, kind) == set(names)

    await holds(rig, kind, [extra])
    number = await waiting(rig, TOOLS[kind], **await set_to(rig, kind, names))
    ((size,),) = await rig.bench.rows(
        "SELECT octet_length(steps::text) FROM operator_requests WHERE number = %s", number
    )
    assert size == MAX_STEPS_BYTES
    await done(rig, number)
    assert await held_names(rig, kind) == set(names)


@pytest.mark.parametrize("kind", KINDS)
async def test_one_byte_more_is_too_large_whichever_way_it_would_go(rig: Rig, kind: str) -> None:
    names = filling(kind, MAX_STEPS_BYTES + 1)
    await made(rig, kind, names)
    await holds(rig, kind, [])
    empty = await set_to(rig, kind, names)
    await too_large(rig, kind, empty, names)  # would wait for a person
    await holds(rig, kind, names)
    await too_large(rig, kind, await set_to(rig, kind, names), names)  # would be made at once
    # Before anything is compared: what was read long ago is not said to have changed.
    await too_large(rig, kind, empty, names)
    assert await rig.rows() == 0


@pytest.mark.parametrize("kind", KINDS)
async def test_a_body_that_is_too_large_names_its_field(rig: Rig, kind: str) -> None:
    await holds(rig, kind, [])
    body = json.dumps(await set_to(rig, kind, [])).encode()
    before = await rig.bench.everything()
    status, answer = await rig.through(
        "PUT", f"/api/identity/{kind}", body + b" " * (256 * 1024 + 1 - len(body))
    )
    error = json.loads(answer)["error"]
    assert (status, error["code"], error["field"]) == (413, "too_large", kind)
    assert await rig.bench.everything() == before


async def tokens(rig: Rig, name: str) -> list[str]:
    rows = await rig.bench.rows(
        "SELECT token::text FROM service_identity_principals WHERE name = %s", name
    )
    return [row[0] for row in rows]


async def test_the_command_and_the_tool_write_the_same_rows(rig: Rig) -> None:
    names = [named(PRINCIPALS, number, 30) for number in range(5000)]
    assert await command("add", "by-command") == 0
    assert await command("set-principals", "by-command", *options(PRINCIPALS, names)) == 0
    await holds(rig, PRINCIPALS, [*names, named(PRINCIPALS, 99_999, 30)])
    first = set(await tokens(rig, NAME))
    await rig.both.ok("set_identity_principals", **await set_to(rig, PRINCIPALS, names))
    assert await held_names(rig, PRINCIPALS) == set(names)
    assert await held_names(rig, PRINCIPALS, "by-command") == set(names)
    by_tool, by_command = await tokens(rig, NAME), await tokens(rig, "by-command")
    assert len(by_tool) == len(by_command) == 5000
    assert len(set(by_tool) | set(by_command)) == 10_000
    assert first.isdisjoint(by_tool)


async def test_an_invalid_principal_at_the_end_writes_nothing(rig: Rig) -> None:
    names = [named(PRINCIPALS, number, 30) for number in range(5000)]
    await holds(rig, PRINCIPALS, names[:2])
    before = await rig.bench.everything()
    wrong = [*names, "public"]
    assert await command("set-principals", NAME, *options(PRINCIPALS, wrong)) == 3
    assert await rig.bench.everything() == before
    error = await rig.both.refused(
        "set_identity_principals", **await set_to(rig, PRINCIPALS, wrong)
    )
    assert error == "invalid"
    assert await rig.bench.everything() == before
