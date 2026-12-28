"""The same facts three ways (``docs/work/M13-20.md`` criterion 1): the command's ``--json``, the
route with the console's token, and the tool, over one catalog with every kind of source,
collection, item and gap. Real PostgreSQL, synthetic data."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core import service_identities as si
from brain.operations.operator_access import MCP_NAME
from tests.operations.console_support import add
from tests.operations.fact_support import ROUTES, Catalog, Commands, ask, same
from tests.operations.mcp_support import identities, serving
from tests.operations.onboard_support import Desk
from tests.operations.support import NOW, AConn, run
from tests.operations.test_console_unreadable import FORMS

pytestmark = pytest.mark.anyio

DOCUMENTATION = Path(__file__).resolve().parents[2] / "docs" / "developer-commands.md"
HOSTILE = "a/b\nstate: live\t\x1b[2J \u202e \u2028 \x7f \u00e9 \u6587\u66f8 \U0001f600"
EMPTY, FULL, OFF = "no collection", "wiki", "off: \u202e\u00c5land"
CODES = ("FetchBroke", "over_the_rule", "a sentence, which is no code")


@pytest.fixture
async def catalog(aconn: AConn) -> Catalog:
    """Sources in each state, live and retired collections, items in each state and every gap."""
    made = Catalog(aconn)
    await identities(aconn)
    found = {
        FULL: await add(aconn, FULL),
        EMPTY: await add(aconn, EMPTY, enabled=False),
        OFF: await add(aconn, OFF, enabled=False),
        "gone": await add(aconn, "gone", removed_at=NOW),
        "unreadable": await add(aconn, "unreadable"),
    }
    await aconn.execute(
        "UPDATE sources SET config = %s::jsonb WHERE name = 'unreadable'", (FORMS["integer"],)
    )
    await aconn.execute("UPDATE sources SET connector_type = 'github' WHERE name = %s", (FULL,))
    await run(aconn, found[OFF], "backfill", "succeeded", NOW)
    await made.finished(found[FULL])
    await made.finished(found[OFF], partial=True)
    for name, source in found.items():
        if name == EMPTY:
            continue
        for external_id, shown, retired in (
            (HOSTILE, f"name of {HOSTILE}", False),
            ("A", "First", False),
            ("a", "Retired", True),
            ("Z/\u0416", "", False),
        ):
            await made.collection(source, external_id, shown, retired=retired)
        await fill(made, source)
    return made


async def fill(made: Catalog, source: UUID) -> None:
    cursor = await made.conn.execute(
        "SELECT external_id, id FROM collections WHERE source_id = %s", (source,)
    )
    ids = dict(await cursor.fetchall())
    for collection in (ids[HOSTILE], ids["a"], None):
        await made.item(source, collection)
        await made.item(source, collection, state=None)
        await made.item(source, collection, state="discovered", crawl=None, entry=None)
        await made.item(source, collection, state="stale", reason="newer_revision", entry="old")
        for state, code in zip(("failed", "skipped", "denied"), CODES, strict=True):
            await made.item(source, collection, state=state, reason=code, crawl=None, entry=None)
        for outcome in (None, "no_extractor", "failed"):
            await made.item(source, collection, outcome=outcome)
        await made.item(source, collection, outcome="failed", failure="encrypted")
        await made.item(source, collection, entry=None)
        await made.item(source, collection, incomplete="too_many_chunks")
        for evidence in ("unknown", "error", None):
            await made.item(source, collection, evidence=evidence)
        # Counted as documents (M07-15): a denied one too; not one of no pages, null or deleted.
        await made.item(source, collection, pages=3)
        await made.item(source, collection, state="denied", reason="x", pages=1)
        await made.item(source, collection, pages=0)
        await made.item(source, collection, deleted=True, pages=2)
    await made.item(source, ids["A"])  # nothing is missing here
    # A file of a repository that the code index does not have (M08-31).
    file, _ = await made.item(source, ids["Z/\u0416"])
    await made.conn.execute(
        "UPDATE assets SET external_id = 'repo/1/file/' || id WHERE id = %s", (file,)
    )


def without_ids(found: dict[str, Any]) -> list[dict[str, Any]]:
    assert found["next"] is None
    assert all(UUID(each["id"]) for each in found["sources"])
    return [
        {key: each for key, each in source.items() if key != "id"} for source in found["sources"]
    ]


async def ids_of(conn: AConn) -> dict[str, str]:
    cursor = await conn.execute("SELECT name, id::text FROM sources ORDER BY name")
    return dict(await cursor.fetchall())


async def test_the_gaps(db_url: str, catalog: Catalog, desk: Desk) -> None:
    commands = Commands(desk)
    ids = await ids_of(catalog.conn)
    async with serving(db_url) as server:
        for only in ({}, {"only_gaps": True}, {"only_gaps": False}):
            option = ["--only-gaps"] if only.get("only_gaps") else []
            whole = await same(server, "list_gaps", **only)
            assert without_ids(whole) == (await commands.gaps(*option))["sources"]
            assert [each["id"] for each in whole["sources"]] == [
                ids[each["name"]] for each in whole["sources"]
            ]
            for name, source in ids.items():
                one = await same(server, "list_gaps", source=source, timeout_seconds=5, **only)
                shown = await commands.gaps(name, "--timeout-seconds", "5", *option)
                assert without_ids(one) == shown["sources"], name
    names = [each["name"] for each in whole["sources"]]
    assert set(names) == set(ids) - {"gone"}
    # The control: the catalog has what the criterion names.
    everything = whole["sources"][names.index(FULL)]["collections"]
    kinds = {gap["kind"] for each in everything for gap in each["gaps"]}
    assert len(kinds) == 10
    textless = {
        each["external_id"]: gap["items"]
        for each in everything
        for gap in each["gaps"]
        if gap["kind"] == "pages_without_text"
    }
    assert textless == {HOSTILE: 2, "a": 2, None: 2}  # "a" is retired
    assert {each["retired"] for each in everything} == {True, False}
    assert None in {each["external_id"] for each in everything}
    states = {"discovered", "indexed", "stale", "denied", "skipped", "failed", "without_state"}
    assert all(any(each[state] for each in everything) for state in states)
    assert {each["state"] for each in whole["sources"]} == {"on", "draft", "off"}


async def test_the_collections(db_url: str, catalog: Catalog, desk: Desk) -> None:
    commands = Commands(desk)
    async with serving(db_url) as server:
        for name, source in (await ids_of(catalog.conn)).items():
            whole = await same(server, "list_collections", source=source)
            assert whole == await commands.retire("list", name)
            assert len(whole["collections"]) == (0 if name == EMPTY else 4)
            for each in whole["collections"]:
                given = {"after": each["external_id"], "limit": 2}
                told = await same(server, "list_collections", source=source, **given)
                assert told == await commands.retire(
                    "list", name, "--after", each["external_id"], "--limit", "2"
                )
                asked = {"source": source, "collection": each["external_id"]}
                one = await same(server, "get_collection", **asked)
                assert one == await commands.retire("show", name, each["external_id"])
                assert one["source_id"] == source
                assert one["name"] == each["name"]


async def test_an_identity(db_url: str, catalog: Catalog, desk: Desk) -> None:
    commands = Commands(desk)
    await si.upsert(catalog.conn, "other", description="kept", enabled=False)
    await si.set_principals(catalog.conn, "other", ["fake:group/a", "fake:group/b"])
    ids = await ids_of(catalog.conn)
    await si.set_sources(catalog.conn, "other", [UUID(ids[FULL])])
    async with serving(db_url) as server:
        for name in (MCP_NAME, "other"):
            assert await same(server, "get_operator", name=name) == await commands.operator(
                "show", name
            )
        held = {"state": "disabled", "principals": 2, "sources": 1, "listed": False}
        assert await same(server, "get_operator", name="other") == held


# --- the stalls, which have no command ------------------------------------------------------------

REASONS = ("service_unavailable", "blob_missing", "blob_damaged", "result_not_reproduced")


async def documented(conn: AConn) -> list[tuple[Any, ...]]:
    """The rows of the query in ``docs/developer-commands.md``, "Extraction stalls"."""
    text = DOCUMENTATION.read_text(encoding="utf-8")
    query = text.partition("## Extraction stalls")[2].partition("```sql\n")[2].partition("```")[0]
    assert query.startswith("SELECT s.id AS source_id")
    return await (await conn.execute(query.encode())).fetchall()


async def test_the_stalls(db_url: str, catalog: Catalog) -> None:
    ids = await ids_of(catalog.conn)
    for name in (FULL, OFF, "gone"):
        for number, reason in enumerate(REASONS, 1):
            await catalog.stall(await catalog.item(UUID(ids[name])), reason, number)
    source = UUID(ids[FULL])
    left_out = [
        await catalog.stall(await catalog.item(source, deleted=True)),
        await catalog.stall(await catalog.item(source, state="failed", reason="x", crawl="failed")),
    ]
    old = await catalog.item(source)
    left_out.append(await catalog.stall(old))
    newer = await catalog.one(
        "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
        "VALUES (%s, 'newer', repeat('cd', 32), 'fetched') RETURNING id",
        old[0],
    )
    await catalog.conn.execute(
        "UPDATE assets SET current_revision_id = %s WHERE id = %s", (newer, old[0])
    )
    rows = await documented(catalog.conn)
    assert len(rows) == 12
    async with serving(db_url) as server:
        whole = await same(server, "list_stalls")
        assert whole["next"] is None
        found = whole["stalls"]
        assert {tuple(each.values())[1:] for each in found} == {
            (str(row[2]), *row[3:6], row[6].isoformat(), row[7].isoformat()) for row in rows
        }
        assert {(each["revision_id"], *each["source"].values()) for each in found} == {
            (str(row[2]), str(row[0]), row[1]) for row in rows
        }
        assert not {str(each) for each in left_out} & {each["revision_id"] for each in found}
        assert [each["revision_id"] for each in found] == sorted(
            each["revision_id"] for each in found
        )
        assert {each["extractor"] for each in found} == {None, "adapter-of-a-service"}
        for name in ids:
            one = await same(server, "list_stalls", source=ids[name])
            assert one["stalls"] == [each for each in found if each["source"]["name"] == name]


async def test_every_body_is_ascii(db_url: str, catalog: Catalog) -> None:
    """``same`` decodes each as ASCII; this says it of the bytes that a name could smuggle."""
    ids = await ids_of(catalog.conn)
    async with serving(db_url) as server:
        for tool, query in (("list_gaps", ""), ("list_collections", f"source={ids[FULL]}")):
            body = (await ask(server, tool, query)).content
            assert all(0x20 <= byte < 0x7F for byte in body), ROUTES[tool]
            assert b"\\u202e" in body
            assert b"\\u007f" in body
