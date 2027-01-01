"""The service identities that read content, over the operator MCP server (``docs/work/M12-85.md``):
what takes away is done at once, what gives waits for a person, who reads what is added and taken
away; and a client learns no principal. Real PostgreSQL, synthetic data.

Mutations: a set that takes one and adds another done at once; the digest not compared on the way to
a direct set, at the look or under the lock; the digest worked out from what is held; the console's
door admitted by the client's routes; the principals in an answer to a client or in ``proposed``
over MCP; ``disable`` leaves a queued request; a stale request can be confirmed."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.core import operator_request_stop as request_stop
from brain.core import service_identities as si
from brain.core.service_identity_held import held
from tests.operations.confirmed_support import DONE, NAMES, confirmed, in_queue, refusal
from tests.operations.mcp_write_support import code
from tests.operations.request_tool_support import Bench, Json, Rig, requests
from tests.operations.support import REQUEST_ID
from tests.operations.unconfirmed_support import insert as insert_source
from tests.operations.unconfirmed_support import second_session, until_a_lock

pytestmark = pytest.mark.anyio

NAME = "agent-runner"
ENG = "fake:group/eng"
OPS = "fake:group/secret-ops"


@pytest.fixture
async def rig(bench: Bench) -> AsyncIterator[Rig]:
    async with requests(bench, operator_identities=NAMES) as made:
        yield made


async def source(rig: Rig, name: str) -> UUID:
    return await insert_source(rig.bench.conn, name, rig.bench.type, {}, enabled=True)


async def stored(rig: Rig, name: str = NAME) -> tuple[bool, set[str], set[UUID]] | None:
    found = await held(rig.bench.conn, name)
    if found is None:
        return None
    return found.enabled, set(found.principals), set(found.sources)


async def digest(rig: Rig) -> str:
    found = await held(rig.bench.conn, NAME)
    assert found is not None
    return found.digest


async def filled(rig: Rig, *, enabled: bool = True) -> tuple[UUID, UUID]:
    """``wiki`` and ``docs``, and an identity that reads ``wiki`` as ``ENG`` and ``OPS``."""
    wiki, docs = await source(rig, "wiki"), await source(rig, "docs")
    await si.upsert(rig.bench.conn, NAME, enabled=enabled)
    await si.set_sources(rig.bench.conn, NAME, [wiki])
    await si.set_principals(rig.bench.conn, NAME, [ENG, OPS])
    return wiki, docs


async def waiting(rig: Rig, tool: str, /, **arguments: object) -> int:
    found = (await rig.both.ok(tool, **arguments))["request"]
    assert (found["state"], found["needs_person"]) == ("waiting", True)
    return int(found["number"])


async def refused(rig: Rig, tool: str, /, **arguments: object) -> str:
    """The code of a refusal that changed no row of any table."""
    before = await rig.bench.everything()
    found = await rig.both.refused(tool, **arguments)
    assert await rig.bench.everything() == before, found
    return found


async def done(rig: Rig, number: int) -> Json:
    """A person confirms and it is carried out; what the person read."""
    seen = await confirmed(rig, number)
    assert await rig.outcome(number) == DONE, await rig.get(number)
    return seen


async def test_a_client_reads_no_principal(rig: Rig) -> None:
    await filled(rig)
    listed = await rig.both.call("list_service_identities")
    one = await rig.both.call("get_service_identity", name=NAME)
    assert (listed.error, one.error) == (False, False), one.text
    for told in (listed, one):
        assert [each for each in (OPS, ENG) if each in told.text] == []
    shown = (await rig.both.ok("get_service_identity", name=NAME))["identity"]
    assert (shown["principals"], shown["sources"]) == (2, [{"name": "wiki", "state": "on"}])
    assert shown["digest"] == await digest(rig)
    assert await rig.both.refused("get_service_identity", name="nobody") == "not_found"


async def test_what_takes_away_is_done_at_once(rig: Rig) -> None:
    wiki, _ = await filled(rig)
    arguments = {"name": NAME, "expected_digest": await digest(rig)}
    narrowed = await rig.both.ok("set_identity_principals", **arguments, principals=[ENG])
    assert (narrowed["changed"], narrowed["removed"], narrowed["principals"]) == (True, 1, 1)
    assert await stored(rig) == (True, {ENG}, {wiki})
    emptied = await rig.both.ok(
        "set_identity_sources", name=NAME, expected_digest=narrowed["digest"], sources=[]
    )
    assert (emptied["removed"], emptied["sources"]) == (1, 0)
    assert await stored(rig) == (True, {ENG}, set())
    assert await rig.both.ok("disable_service_identity", name=NAME) == {
        "state": "disabled",
        "changed": True,
    }
    assert await stored(rig) == (False, {ENG}, set())
    assert await rig.rows() == 0


async def test_what_was_read_before_a_change_changes_nothing(rig: Rig) -> None:
    """The direct way compares the digest too: else a set that narrowed when it was made up could
    give back what has been taken away since."""
    await filled(rig)
    old = await digest(rig)
    await si.set_principals(rig.bench.conn, NAME, [ENG])
    for principals in ([ENG], [ENG, OPS], []):
        arguments = {"name": NAME, "expected_digest": old, "principals": principals}
        assert await refused(rig, "set_identity_principals", **arguments) == "changed"


async def test_the_digest_is_not_worked_out_from_what_is_held(rig: Rig) -> None:
    """A client knows the name, the number of the principals and the sources. Were the digest made
    from what is held, it could try principals on it without a request."""
    await filled(rig)
    seen = []
    for principals in ([ENG, OPS], [ENG], [ENG, OPS]):  # the first and the last hold the same
        await si.set_principals(rig.bench.conn, NAME, principals)
        shown = (await rig.both.ok("get_service_identity", name=NAME))["identity"]
        assert shown["digest"] == await digest(rig)
        seen.append(shown["digest"])
    assert len(set(seen)) == 3


async def test_a_change_between_the_look_and_the_lock_is_seen(rig: Rig) -> None:
    """Narrowing both principals to one, while somebody else leaves the other one alone: made, it
    would give the first back with no person."""
    wiki, _ = await filled(rig)
    arguments: dict[str, Any] = {
        "name": NAME,
        "expected_digest": await digest(rig),
        "principals": [ENG],
    }
    async with second_session(rig.bench.url) as other:
        async with other.transaction():
            await si.state(other, NAME, lock=True)
            act = asyncio.ensure_future(rig.both.call("set_identity_principals", **arguments))
            await until_a_lock(rig.bench.conn)  # it has looked, and waits for the row
            await si.set_principals(other, NAME, [OPS])
        assert code(await act) == "changed"
    assert await stored(rig) == (True, {OPS}, {wiki})
    assert await rig.rows() == 0


@pytest.mark.parametrize(
    ("action", "kind", "asked", "since"),
    [
        ("identity_set_sources", "sources", ["wiki"], ["docs"]),
        ("identity_set_principals", "principals", [ENG], [OPS]),
    ],
    ids=["sources", "principals"],
)
async def test_a_confirmed_set_of_an_identity_that_changed_since_is_not_made(
    rig: Rig, action: str, kind: str, asked: list[str], since: list[str]
) -> None:
    wiki, docs = await filled(rig)
    await si.set_sources(rig.bench.conn, NAME, [wiki, docs])
    step = {"action": action, "name": NAME, "expected_digest": await digest(rig), kind: asked}
    if kind == "sources":
        await si.set_sources(rig.bench.conn, NAME, [docs])
    else:
        await si.set_principals(rig.bench.conn, NAME, since)
    before = await stored(rig)
    number = await in_queue(rig.bench, None, step)
    rig.performer.wake()
    assert refusal(await rig.ended(number)) == ("failed", "changed", "changed")
    assert await stored(rig) == before


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/identities"),
        ("GET", f"/api/identity?name={NAME}"),
        ("POST", "/api/identity/disable"),
        ("PUT", "/api/identity/sources"),
        ("PUT", "/api/identity/principals"),
    ],
)
async def test_the_console_s_door_has_none_of_the_client_s_routes(
    rig: Rig, method: str, path: str
) -> None:
    await filled(rig)
    headers = {"X-Request-ID": REQUEST_ID, "Authorization": f"Bearer {rig.bench.console.token()}"}
    body = {"name": NAME, "expected_digest": await digest(rig), "sources": [], "principals": []}
    before = await rig.bench.everything()
    transport = httpx.ASGITransport(rig.server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        answer = await http.request(method, path, headers=headers, json=body)
    assert answer.status_code == 403, answer.text
    assert await rig.bench.everything() == before


@pytest.mark.parametrize("new", [["wiki", "docs"], ["docs"]], ids=["more", "another"])
async def test_what_gives_waits_for_a_person(rig: Rig, new: list[str]) -> None:
    wiki, docs = await filled(rig)
    arguments = {"name": NAME, "expected_digest": await digest(rig), "sources": new}
    number = await waiting(rig, "set_identity_sources", **arguments)
    assert await stored(rig) == (True, {ENG, OPS}, {wiki})

    told = await rig.tool("get_request", number=number)
    assert OPS not in told.text
    seen = await done(rig, number)
    reading = seen["proposed"]["reading"]
    assert (reading["state"], reading["current"], reading["principals"]) == (
        "enabled",
        True,
        [ENG, OPS],
    )
    assert reading["sources"] == [{"name": "wiki", "state": "on"}]
    assert reading["adds"] == {"sources": ["docs"], "principals": []}
    assert reading["takes"]["sources"] == ([] if "wiki" in new else ["wiki"])
    assert await stored(rig) == (True, {ENG, OPS}, {wiki, docs} if "wiki" in new else {docs})


async def test_a_person_reads_the_principals_that_are_added(rig: Rig) -> None:
    await filled(rig)
    new = "fake:group/new"
    arguments = {"name": NAME, "expected_digest": await digest(rig), "principals": [ENG, new]}
    number = await waiting(rig, "set_identity_principals", **arguments)
    told = await rig.tool("get_request", number=number)
    assert OPS not in told.text
    reading = (await rig.get(number))["proposed"]["reading"]
    assert (reading["principals"], reading["principal_count"]) == (None, 2)
    assert reading["takes"]["principals"] is None
    seen = await done(rig, number)
    assert seen["proposed"]["reading"]["adds"]["principals"] == [new]
    assert seen["proposed"]["reading"]["takes"]["principals"] == [OPS]
    assert await stored(rig) == (True, {ENG, new}, {(await source_id(rig, "wiki"))})


async def source_id(rig: Rig, name: str) -> UUID:
    ((found,),) = await rig.bench.rows("SELECT id FROM sources WHERE name = %s", name)
    return UUID(str(found))


async def test_add_and_switch_on(rig: Rig) -> None:
    await source(rig, "wiki")
    number = await waiting(rig, "change_service_identity", action="add", name=NAME)
    assert await stored(rig) is None
    await done(rig, number)
    assert await stored(rig) == (False, set(), set())
    arguments = {"action": "enable", "name": NAME, "expected_digest": await digest(rig)}
    number = await waiting(rig, "change_service_identity", **arguments)
    assert await stored(rig) == (False, set(), set())
    await done(rig, number)
    assert await stored(rig) == (True, set(), set())


async def test_what_changed_after_it_was_asked_cannot_be_confirmed(rig: Rig) -> None:
    await filled(rig, enabled=False)
    arguments = {"action": "enable", "name": NAME, "expected_digest": await digest(rig)}
    number = await waiting(rig, "change_service_identity", **arguments)
    await si.set_principals(rig.bench.conn, NAME, [ENG])
    seen = await rig.read(number)
    assert (seen["confirmable"], seen["proposed"]["reading"]["current"]) == (False, False)
    status, _ = await rig.confirm(seen)
    assert status in (409, 422)
    assert (await stored(rig) or (None,))[0] is False


async def test_what_is_never_asked_for(rig: Rig) -> None:
    await filled(rig)
    await si.upsert(rig.bench.conn, NAMES[0], enabled=False)
    listed = {"name": NAMES[0], "expected_digest": "0" * 64}
    for tool, arguments in (
        ("change_service_identity", {"action": "add", "name": NAMES[0]}),
        ("change_service_identity", {"action": "add", "name": "operator-mcp"}),
        ("disable_service_identity", {"name": NAMES[0]}),
        ("set_identity_sources", {**listed, "sources": ["wiki"]}),
        (
            "change_service_identity",
            {"action": "enable", "name": NAME, "expected_digest": "0" * 64},
        ),
        (
            "set_identity_sources",
            {"name": NAME, "expected_digest": await digest(rig), "sources": ["gone"]},
        ),
        (
            "set_identity_principals",
            {"name": NAME, "expected_digest": await digest(rig), "principals": ["public"]},
        ),
    ):
        code = await refused(rig, tool, **arguments)
        assert code in ("invalid", "changed"), (tool, code)


async def test_a_set_is_not_asked_for_on_the_route_of_the_requests(rig: Rig) -> None:
    await filled(rig)
    step = {"action": "identity_set_sources", "name": NAME, "sources": []}
    step["expected_digest"] = await digest(rig)
    body = {"source": None, "expected_digest": None, "steps": [step]}
    status, found = await rig.asked(json.dumps(body).encode())
    assert (status, found["code"]) == (422, "invalid")
    assert await rig.rows() == 0


async def test_a_confirmed_set_whose_requests_were_not_ended_is_not_done(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It takes a principal away, so it ends what would give it back. When that cannot be done the
    set is written all the same, and nobody may read `done`."""
    wiki, _ = await filled(rig)
    step = {"action": "identity_set_principals", "name": NAME, "principals": [ENG]}
    step["expected_digest"] = await digest(rig)

    async def broken(*_: object) -> None:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(request_stop, "ended", broken)
    number = await in_queue(rig.bench, None, step)
    rig.performer.wake()
    assert await rig.outcome(number) == (
        "failed",
        "unavailable",
        [("unknown", "unavailable")],
    )
    assert await stored(rig) == (True, {ENG}, {wiki})


@pytest.mark.parametrize("how", ["disable", "narrow"])
async def test_what_takes_away_ends_a_queued_request(rig: Rig, how: str) -> None:
    await filled(rig)
    step = {"action": "identity_enable", "name": NAME, "expected_digest": await digest(rig)}
    number = await in_queue(rig.bench, None, step)
    if how == "disable":
        await rig.both.ok("disable_service_identity", name=NAME)
    else:
        arguments = {"name": NAME, "expected_digest": await digest(rig), "sources": []}
        await rig.both.ok("set_identity_sources", **arguments)
    assert (await rig.stored(number))["state"] == "running"
    assert (await rig.get(number))["state"] == "lost"
