"""The work of the role ``console`` (M12-36 criteria 3 and 4): every request that the page makes and
every tool that writes, in the app that the console's process serves. The process itself is in
``tests/worker/test_database_roles.py``. Synthetic data only."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.core.connector_api import Source
from brain.operations.database_grants_policy import Role
from tests.core.operator_request_support import TEST, put
from tests.operations.console_support import add, approve
from tests.operations.console_write_support import ENTERED, Bench, make_bench, shown_for_a_test
from tests.operations.fact_support import ROUTES, Catalog
from tests.operations.mcp_support import IDENTITIES
from tests.operations.mcp_write_support import doors
from tests.operations.request_tool_support import Rig, requests
from tests.operations.role_work import Place, Work, scraped, seed_metrics
from tests.operations.support import OPERATOR, CountingConnections, Harness, operator
from tests.operations.unconfirmed_support import insert
from tests.search.support import World

HELPER = "helper"


READER = "role-work-reader"


async def _ask_what_is_known(source: Source) -> None:
    """As the platform's own connectors do in a dry run."""
    (item,) = await source.known.live_after(None, 10)
    assert item.source_revision is not None
    assert item.change_key is not None
    assert item.evidence_digest is not None
    assert set(await source.known.lookup(["known"])) == {"known"}


async def facts(bench: Bench) -> None:
    """The six reads of M13-20, with a row for each to find, in a source of their own."""
    source = await add(bench.conn, f"facts-{uuid4().hex}")
    made = Catalog(bench.conn)
    collection = await made.collection(source, "A")
    await made.item(source, collection)
    stalled = await made.stall(await made.item(source, collection, outcome="failed"))
    await operator(bench.conn)
    asked = {
        "list_gaps": f"source={source}",
        "list_collections": f"source={source}",
        "get_collection": f"source={source}&collection=A",
        "get_operator": f"name={OPERATOR}",
        "check_database_roles": "",
        "list_stalls": f"source={source}",
    }
    assert set(asked) == set(ROUTES)
    found = {}
    for tool, query in asked.items():
        answer = await bench.console.get(f"{ROUTES[tool]}?{query}")
        assert answer.status_code == 200, (tool, answer.text)
        found[tool] = answer.json()
    (one,) = found["list_gaps"]["sources"]
    (held,) = (each for each in one["collections"] if each["external_id"] == "A")
    assert {gap["kind"] for gap in held["gaps"]} == {"extraction_failed"}
    assert found["get_collection"]["id"] == str(collection)
    assert [each["external_id"] for each in found["list_collections"]["collections"]] == ["A"]
    assert found["get_operator"]["state"] == "enabled"
    assert [each["revision_id"] for each in found["list_stalls"]["stalls"]] == [str(stalled)]


async def unconfirmed(bench: Bench) -> None:
    """A source that a client added (M13-28): looked at, confirmed by a test and by an edit, each
    from a mark of its own; beside it one that uses the same mounted credential."""
    config = {"token_ref": "placed"}
    other = await add(bench.conn, f"other-{uuid4().hex}", config=config)
    await approve(bench.conn, other, "placed")
    for act in ("test", "edit"):
        name = f"client-{uuid4().hex}"
        await insert(bench.conn, name, bench.type, config)
        checked = await bench.ok("POST", "/check", bench.definition(name, config))
        assert checked["exists"] is True
        listed = (await bench.ok("GET", ""))["sources"]
        (source,) = (each for each in listed if each["name"] == name)
        detail = await bench.detail(source)
        assert detail["unconfirmed"] is True
        assert str(other) in str(detail["review"]["credentials"])
        if act == "test":
            await bench.ok("POST", f"/{detail['id']}/test", shown_for_a_test(detail))
        else:
            await bench.edited(detail, {**config, "page": "2"}, unconfirmed_shown=True)
        assert (await bench.detail(source))["unconfirmed"] is False


async def client(bench: Bench, role: CountingConnections) -> None:
    """Each tool of the operator MCP server that writes (M13-17), and its two bounds. Work that a
    refused right has ended leaves its source behind: the owner of the tables removes those first,
    or the 21st repetition would find no place."""
    await bench.conn.execute(
        "UPDATE sources SET enabled = false, removed_at = now() "
        "WHERE unconfirmed AND removed_at IS NULL"
    )
    async with doors(bench, connections=role) as both:
        config = {**ENTERED, "x": 1}
        name = f"tool-{uuid4().hex}"
        await both.ok("check_source", **bench.definition(name, config))
        source = await both.add(name, config)
        await both.ok("check_source", **bench.definition(name, {"x": 1}))
        assert not (await both.edit(source, {"x": 2}, schedule="0 * * * *")).error
        await bench.conn.execute("UPDATE sources SET enabled = true WHERE id = %s", (source["id"],))
        for tool in ("sync_source", "disable_source", "unapprove_source"):
            await both.one(tool, source)


async def asked_for(bench: Bench, role: CountingConnections, source: dict[str, Any]) -> None:
    """The tools for requests (M13-29) and what the process does with them: asked for, taken,
    carried out and ended; looked at; one that waits is withdrawn, one confirmed and carried out,
    and one rejected (M13-18). The owner of the table puts those there, and empties it first, for
    its bounds."""
    await bench.conn.execute("TRUNCATE operator_requests")
    async with requests(bench, connections=role) as rig:
        number = await rig.ask(source)
        assert await rig.outcome(number) == ("done", None, [("done", None)])

        async def waiting() -> int:
            return await put(
                bench.conn,
                "waiting",
                steps=[TEST],
                source_id=UUID(source["id"]),
                settings_digest=source["settings_digest"],
            )

        waits = await waiting()
        assert len((await rig.ok("list_requests"))["requests"]) == 2
        assert (await rig.get(waits))["confirmable"] is True
        await rig.ok("withdraw_request", number=waits)
        confirmed, rejected = await waiting(), await waiting()
        assert (await rig.confirm(await rig.read(confirmed)))[0] == 202
        assert await rig.outcome(confirmed) == ("done", None, [("done", None)])
        assert (await rig.reject(rejected))[0] == 200


async def read_as(rig: Rig, done: Callable[..., Awaitable[None]], source: str) -> None:
    """A service identity that reads content (M12-85): each step that a person confirms, and what a
    client does directly."""
    await rig.bench.conn.execute("DELETE FROM service_identities WHERE name = %s", (READER,))
    await done("change_service_identity", name=READER, action="add")

    async def read() -> str:
        found = await rig.both.ok("get_service_identity", name=READER)
        return str(found["identity"]["digest"])

    for tool, values in (
        ("set_identity_sources", {"sources": [source]}),
        ("set_identity_principals", {"principals": ["fake:group/a"]}),
    ):
        await done(tool, name=READER, expected_digest=await read(), **values)
    await done(
        "change_service_identity", name=READER, action="enable", expected_digest=await read()
    )
    await rig.both.ok("list_service_identities")
    for tool, kind in (
        ("set_identity_principals", "principals"),
        ("set_identity_sources", "sources"),
    ):
        await rig.both.ok(tool, name=READER, expected_digest=await read(), **{kind: []})
    await rig.both.ok("disable_service_identity", name=READER)


async def changed(bench: Bench, role: CountingConnections, source: dict[str, Any]) -> None:
    """Each change that a client asks for and a person confirms (M13-25): an edit of a confirmed
    source, a collection retired and taken back, an operator identity added, disabled and enabled,
    and a source removed. The owner of the tables clears what an earlier repetition has left."""
    await bench.conn.execute("TRUNCATE operator_requests")
    await bench.conn.execute("DELETE FROM service_identities WHERE name = %s", (HELPER,))
    await Catalog(bench.conn).collection(UUID(source["id"]), "gone")
    async with requests(bench, connections=role) as rig:

        async def done(tool: str, **arguments: Any) -> None:
            number = (await rig.both.ok(tool, **arguments))["request"]["number"]
            assert (await rig.confirm(await rig.read(number)))[0] == 202, tool
            state, code, _ = await rig.outcome(number)
            assert (state, code) == ("done", None), tool

        held = await bench.detail(source)
        asked = bench.edit_by_a_client(held, {**ENTERED, "page": "3"})
        await done("edit_source", source=held["id"], **asked)
        shown = await bench.detail(source)
        about = {"source": shown["id"], "expected_digest": shown["settings_digest"]}
        for tool in ("retire_collection", "reinstate_collection"):
            await done(tool, **about, collection="gone")
        for action in ("add", "disable", "enable"):
            await done("change_operator", name=HELPER, action=action)
        await read_as(rig, done, str(shown["name"]))
        await done("remove_source", **about)


@asynccontextmanager
async def console_work(place: Place) -> AsyncIterator[Work]:
    """Sign in, ask the operator's facts, look at a source that a client added, call the tools of a
    client, add, read, store and approve a credential, test, carry out what a client asks for,
    switch on, sync, edit, switch off and remove; a refused request; and the metrics, which this
    process serves too. The facts come early: a right that they alone need is refused soon."""
    async with await psycopg.AsyncConnection.connect(place.url, autocommit=True) as conn:
        base = place.tmp / f"console-{uuid4().hex[:8]}"
        base.mkdir()
        owner = await make_bench(place.url, conn, base)
        await seed_metrics(conn, "console")
        role = CountingConnections(place.as_role(Role.CONSOLE))
        bench = owner.rebuilt(
            connections=role,
            operator_metrics_cache_seconds=0,
            purge_retention_seconds=86_400,
            operator_identities=[*IDENTITIES, HELPER],
        )
        bench.backend.add("item", "docs/item.txt", b"text", principals=[f"{bench.type}:group/g"])
        bench.connector.hook = _ask_what_is_known
        world = World(place.url)

        async def work() -> None:
            await facts(bench)
            await unconfirmed(bench)
            await client(bench, role)
            source = await bench.add(f"wiki-{uuid4().hex}", ENTERED)
            await bench.ok("GET", "")
            source = await bench.approve(await bench.store(source))
            await world.add(UUID(source["id"]), "known")
            tested = (await bench.post(source, "test"))["report"]
            assert tested["passed"] is True, tested
            await asked_for(bench, role, source)
            await bench.post(source, "enable")
            await bench.post(source, "sync")
            detail = await bench.detail(source)
            source = await bench.edited(detail, {**ENTERED, "page": "2"})
            await bench.post(source, "disable")
            await changed(bench, role, await bench.detail(source))
            refused = await bench.send("GET", "", token=bench.console.token(name="nobody"))
            assert refused.status_code == 403
            console = bench.console
            await scraped(Harness(console.app, console.fake, role, console.clock))

        yield work
