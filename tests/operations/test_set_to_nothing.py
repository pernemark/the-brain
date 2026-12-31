"""A set that gives a reading identity nothing new ends the requests that would widen it, also when
it changes nothing (``docs/work/M12-123.md``): by the command, over MCP and as a step of a request.
Real PostgreSQL, synthetic data.

Mutations: requests ended only when the set takes something away; ended also when the set only
gives; the request of the step itself ended; no ``NotEnded`` when the set changed nothing."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from brain.core import service_identities as si
from tests.core.operator_request_support import put, row
from tests.operations.confirmed_support import DONE, NAMES, in_queue
from tests.operations.mcp_write_support import code
from tests.operations.request_tool_support import Bench, Rig, requests
from tests.operations.test_service_identity_commands import (
    ENG,
    NAME,
    OPS,
    Stand,
    stand,
)
from tests.operations.test_service_identity_requests import OPS as SECRET_OPS
from tests.operations.test_service_identity_requests import digest, filled, rig, stored
from tests.operations.unconfirmed_support import second_session

pytestmark = pytest.mark.anyio

__all__ = ["rig", "stand"]

KINDS = ["sources", "principals"]
VALUES = {"sources": "wiki", "principals": ENG}
FLAGS = {"sources": "--source", "principals": "--principal"}
ENDED = "operator requests ended"


@pytest.fixture
async def quiet(bench: Bench) -> AsyncIterator[Rig]:
    """Nothing is carried out: what is queued stays so until a set ends it."""
    async with requests(bench, performs=False, operator_identities=NAMES) as made:
        yield made


def widening(kind: str, expected: str, value: str | None = None) -> dict[str, Any]:
    """A step that gives the identity something."""
    return {
        "action": f"identity_set_{kind}",
        "name": NAME,
        "expected_digest": expected,
        kind: [value or VALUES[kind]],
    }


async def prepared(stand: Stand, kind: str, *, held: bool) -> list[str]:
    """``wiki`` and ``docs``, and an identity that holds nothing, or ``wiki`` or ``ENG``; the
    arguments of the command that sets ``kind`` to what it holds."""
    await stand.source("wiki")
    await stand.source("docs")
    await stand.ok("add", NAME)
    argv = [f"set-{kind}", NAME]
    if held:
        argv += [FLAGS[kind], VALUES[kind]]
        await stand.ok(*argv)
    return argv


async def state_of(stand: Stand, number: int) -> str:
    """``lost`` for a row that was ended: its lease has run out."""
    found = await row(stand.owner, number)
    ((over,),) = await (
        await stand.owner.execute(
            "SELECT state = 'running' AND lease_until <= clock_timestamp() "
            "FROM operator_requests WHERE number = %s",
            (number,),
        )
    ).fetchall()
    return "lost" if over else str(found["state"])


@pytest.mark.parametrize("state", ["queued", "running"], ids=["queued", "taken"])
@pytest.mark.parametrize("held", [False, True], ids=["nothing", "what it holds"])
@pytest.mark.parametrize("kind", KINDS)
async def test_a_set_that_changes_nothing_ends_what_would_widen(
    stand: Stand, kind: str, held: bool, state: str
) -> None:
    argv = await prepared(stand, kind, held=held)
    before = await stand.stored()
    value = None if not held else {"sources": "docs", "principals": OPS}[kind]
    step = widening(kind, await stand.digest(), value)
    number = await put(stand.owner, state, steps=[step])
    other = {**step, "name": "somebody-else"}
    kept = await put(stand.owner, state, steps=[other])

    found = await stand.run(*argv, "--json")

    assert found.code == 0, found.err + found.out
    assert '"changed": false' in found.out
    assert await state_of(stand, number) == "lost"
    assert await state_of(stand, kept) == state
    assert await stand.stored() == before
    if not held:
        assert [(each.principals, each.sources) for each in before] == [(frozenset(), frozenset())]
    assert ENDED in found.err


@pytest.mark.parametrize("kind", KINDS)
async def test_a_set_that_only_gives_leaves_the_requests(stand: Stand, kind: str) -> None:
    argv = await prepared(stand, kind, held=False)
    number = await put(stand.owner, "queued", steps=[widening(kind, await stand.digest())])
    written = await stand.ok(*argv, FLAGS[kind], VALUES[kind])
    assert (written["changed"], written["removed"]) == (True, [])
    assert await state_of(stand, number) == "queued"


@pytest.mark.parametrize("kind", KINDS)
async def test_without_a_request_a_set_that_changes_nothing_says_and_records_as_before(
    stand: Stand, kind: str
) -> None:
    argv = await prepared(stand, kind, held=True)
    found = await stand.run(*argv, "--json")
    assert found.code == 0, found.err
    assert found.out == ('{"state": "disabled", "changed": false, "added": [], "removed": []}\n')
    assert ENDED not in found.err
    assert f"service identity {kind} set" not in found.err


@pytest.mark.parametrize("takes", [True, False], ids=["takes away", "changes nothing"])
@pytest.mark.parametrize("kind", KINDS)
async def test_the_command_says_when_the_requests_are_not_ended(
    stand: Stand, kind: str, takes: bool
) -> None:
    argv = await prepared(stand, kind, held=True)
    if takes:
        argv = argv[:2]
    number = await put(stand.owner, "queued", steps=[widening(kind, await stand.digest())])
    async with second_session(stand.url) as other, other.transaction():
        await other.execute("SELECT 1 FROM operator_requests FOR UPDATE")
        found = await stand.run(*argv)
    assert found.code == 1, found.out + found.err
    assert "could not be ended" in found.err
    assert f"changed: {str(takes).lower()}" in found.out
    assert await state_of(stand, number) == "queued"
    held_now = await si.every(stand.owner)
    assert [len(each.principals) + len(each.sources) for each in held_now] == [0 if takes else 1]


async def over_mcp(rig: Rig, kind: str, *, takes: bool = False) -> dict[str, Any]:
    """The arguments of the tool that sets ``kind`` to what is held, or to nothing."""
    values = {"sources": ["wiki"], "principals": [ENG, SECRET_OPS]}[kind]
    return {"name": NAME, "expected_digest": await digest(rig), kind: [] if takes else values}


@pytest.mark.parametrize("state", ["queued", "running"], ids=["queued", "taken"])
@pytest.mark.parametrize("kind", KINDS)
async def test_over_mcp_a_set_that_changes_nothing_ends_them(
    quiet: Rig, kind: str, state: str
) -> None:
    await filled(quiet)
    before = await stored(quiet)
    number = await put(quiet.bench.conn, state, steps=[widening(kind, await digest(quiet))])
    answer = await quiet.both.ok(f"set_identity_{kind}", **await over_mcp(quiet, kind))
    assert (answer["changed"], answer["removed"]) == (False, 0)
    assert (await quiet.get(number))["state"] == "lost"
    assert await stored(quiet) == before


@pytest.mark.parametrize("takes", [True, False], ids=["takes away", "changes nothing"])
@pytest.mark.parametrize("kind", KINDS)
async def test_over_mcp_the_word_when_the_requests_are_not_ended(
    quiet: Rig, kind: str, takes: bool
) -> None:
    wiki, _ = await filled(quiet)
    number = await put(quiet.bench.conn, "running", steps=[widening(kind, await digest(quiet))])
    arguments = await over_mcp(quiet, kind, takes=takes)
    async with second_session(quiet.bench.url) as other, other.transaction():
        await other.execute("SELECT 1 FROM operator_requests FOR UPDATE")
        assert code(await quiet.both.call(f"set_identity_{kind}", **arguments)) == "not_ended"
    principals = set() if takes and kind == "principals" else {ENG, SECRET_OPS}
    sources = set() if takes and kind == "sources" else {wiki}
    assert await stored(quiet) == (True, principals, sources)
    assert (await quiet.get(number))["state"] == "running"


@pytest.mark.parametrize("takes", [True, False], ids=["takes away", "changes nothing"])
async def test_twenty_that_wait_stop_neither(quiet: Rig, takes: bool) -> None:
    await filled(quiet)
    waiting = [await put(quiet.bench.conn, "waiting") for _ in range(20)]
    taken = await put(quiet.bench.conn, "running", steps=[widening("sources", await digest(quiet))])
    arguments = await over_mcp(quiet, "sources", takes=takes)
    answer = await quiet.both.ok("set_identity_sources", **arguments)
    assert answer["changed"] is takes
    assert (await quiet.get(taken))["state"] == "lost"
    assert {(await row(quiet.bench.conn, each))["state"] for each in waiting} == {"waiting"}


@pytest.mark.parametrize("kind", KINDS)
async def test_a_step_ends_the_others_and_not_itself(
    rig: Rig, kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    await filled(rig)
    before = await stored(rig)
    expected = await digest(rig)
    other = await put(rig.bench.conn, "running", steps=[widening(kind, expected)])
    same = {"sources": ["wiki"], "principals": [ENG, SECRET_OPS]}[kind]
    own = await in_queue(rig.bench, None, {**widening(kind, expected), kind: same})
    caplog.set_level(logging.INFO, logger="brain.core.operator_request_stop")
    rig.performer.wake()
    assert await rig.outcome(own) == DONE, await rig.get(own)
    # One was ended, the other: a step that ended its own request too would count two.
    ended = [each for each in caplog.records if each.getMessage() == ENDED]
    assert [vars(each)["fields"]["count"] for each in ended] == [1]
    assert (await rig.get(other))["state"] == "lost"
    assert await stored(rig) == before
