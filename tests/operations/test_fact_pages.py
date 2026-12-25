"""The pages of the long lists, and that each is one snapshot (``docs/work/M13-20.md`` criteria 5
and 6). What the walk has to give is what the command prints. Real PostgreSQL, synthetic data."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from brain.core.catalog.source_removal import remove
from brain.operations import gap_page_calc, gaps, operator_access
from brain.operations.fact_query_policy import COLLECTIONS, GAPS, checked
from brain.operations.fact_query_policy import STALLS as STALLED
from brain.operations.fact_routes import FactRoutes
from brain.operations.operator_read import OperatorReads
from brain.operations.read_snapshot import read_snapshot
from tests.operations.console_support import add
from tests.operations.fact_support import Catalog, ask, walk, written
from tests.operations.mcp_support import Server, identities, serving
from tests.operations.support import AConn

pytestmark = pytest.mark.anyio

ROW = 256 * 1024
LARGE, SMALL = 1050, 60
BULK = (
    "INSERT INTO collections (source_id, external_id, name) "
    "SELECT %(s)s, 'c' || g, 'n' || g FROM generate_series(1, %(n)s) g",
    "INSERT INTO assets (source_id, collection_id, external_id, path) "
    "SELECT %(s)s, id, 'i' || external_id, 'p' FROM collections WHERE source_id = %(s)s",
    "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
    "SELECT id, 'r', repeat('ab', 32), 'fetched' FROM assets WHERE source_id = %(s)s",
    "UPDATE assets a SET current_revision_id = r.id FROM asset_revisions r "
    "WHERE r.asset_id = a.id AND a.source_id = %(s)s",
    # One collection in a hundred misses something.
    "INSERT INTO coverage_items (asset_id, source_id, collection_id, state, reason, updated_at) "
    "SELECT a.id, a.source_id, a.collection_id, CASE WHEN lost THEN 'failed' ELSE 'indexed' END, "
    "CASE WHEN lost THEN 'FetchBroke' END, now() FROM assets a, LATERAL "
    "(SELECT a.external_id LIKE '%%00' AS lost) l WHERE a.source_id = %(s)s",
    "INSERT INTO extractions (content_hash, media_type, extractor, extractor_version, status, "
    "result_hash) VALUES (repeat('ab', 32), 'text/plain', %(s)s::text, '1', 'extracted', "
    "repeat('ab', 32))",
    "INSERT INTO revision_extractions (revision_id, asset_id, selection, outcome, extraction_id) "
    "SELECT a.current_revision_id, a.id, 's', 'extracted', x.id FROM assets a, extractions x "
    "WHERE a.source_id = %(s)s AND x.extractor = %(s)s::text",
    "INSERT INTO search_index_entries (asset_id, source_id, revision_id, meta_digest, "
    "terms_layout, index_name, chunks, indexed_at) SELECT id, source_id, current_revision_id, "
    "sha256(''), 'v1', 'synthetic', 1, now() FROM assets WHERE source_id = %(s)s",
    "WITH made AS (INSERT INTO permission_evidence (asset_id, status, read_at) "
    "SELECT id, 'known', now() FROM assets WHERE source_id = %(s)s RETURNING id, asset_id) "
    "UPDATE assets a SET current_evidence_id = m.id FROM made m WHERE m.asset_id = a.id",
)


async def fill(conn: AConn, source: UUID, collections: int) -> None:
    for statement in BULK if collections else ():
        await conn.execute(statement.encode(), {"s": source, "n": collections})


async def seed(conn: AConn) -> dict[str, UUID]:
    """One large source, and sixty with none to three collections."""
    await identities(conn)
    found = {}
    for number in range(SMALL):
        name = f"small {number:02}"
        found[name] = await add(conn, name)
        await fill(conn, found[name], number % 4)
    found["large"] = await add(conn, "large")
    await fill(conn, found["large"], LARGE)
    await conn.execute("ANALYZE")
    return found


Rows = list[tuple[str, str | None]]


def rows_of(sources: Iterable[dict[str, Any]]) -> Rows:
    """Every row in its order: a source without a collection to show is one."""
    return [
        (source["name"], each)
        for source in sources
        for each in [each["external_id"] for each in source["collections"]] or [None]
    ]


async def expected(conn: AConn, name: str | None = None, *, only_gaps: bool = False) -> Rows:
    return rows_of(await gaps.report(conn, name, only_gaps=only_gaps, timeout_seconds=60))


async def in_pages(conn: AConn, route: str, **asked: Any) -> AsyncIterator[dict[str, Any]]:
    """Every page by the function of ``route``, over one connection: for the pages of a few rows,
    of which there are a thousand. Each ``next`` goes through the check of the query."""
    find = FactRoutes(cast("OperatorReads", None)).finders[route]
    pairs = [(key, str(value)) for key, value in asked.items()]
    after: list[tuple[str, str]] = []
    while True:
        async with read_snapshot(conn, timeout_seconds=60):
            page = await find(conn, checked(route, [*pairs, *after]))
        yield dict(page)
        if page["next"] is None:
            return
        after = [("after", str(page["next"]))]


async def gap_pages(conn: AConn, limit: int, **asked: Any) -> list[Rows]:
    return [rows_of(page["sources"]) async for page in in_pages(conn, GAPS, limit=limit, **asked)]


def read_once(patched: pytest.MonkeyPatch) -> None:
    """Each source is read once in a walk: the catalog does not change, and a page of one row
    reads as much of a large source as a page of 500."""
    real, held = gaps._source, {}

    async def source(conn: Any, state: Any, only_gaps: bool) -> Any:
        key = (state.id, only_gaps)
        if key not in held:
            held[key] = await real(conn, state, only_gaps)
        return held[key]

    patched.setattr(gaps, "_source", source)


def joined(pages: Iterable[Rows]) -> Rows:
    return [row for page in pages for row in page]


async def test_the_pages_of_the_gaps_are_the_report(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = str((await seed(aconn))["large"])
    whole = await expected(aconn)
    missing = await expected(aconn, only_gaps=True)
    assert len(whole) == LARGE + 15 * (1 + 1 + 2 + 3)
    assert len(missing) == 10 + SMALL
    async with serving(db_url) as server:
        for asked, rows in (({}, whole), ({"only_gaps": True}, missing)):
            pages = [
                rows_of(page["sources"])
                async for page in walk(server, "list_gaps", "sources", limit=500, **asked)
            ]
            assert joined(pages) == rows
            assert len(pages) == -(-len(rows) // 500)
    with monkeypatch.context() as patched:
        read_once(patched)
        for limit in (1, 7):
            pages = await gap_pages(aconn, limit)
            assert joined(pages) == whole
            assert [len(page) for page in pages[:-1]] == [limit] * (len(pages) - 1)
            assert 1 <= len(pages[-1]) <= limit
            assert joined(await gap_pages(aconn, limit, only_gaps="true")) == missing
        large = await expected(aconn, "large")
        assert joined(await gap_pages(aconn, 7, source=source)) == large


async def test_the_pages_of_the_collections(db_url: str, aconn: AConn) -> None:
    await identities(aconn)
    source = await add(aconn, "large")
    await fill(aconn, source, LARGE)
    names = sorted(f"c{number}" for number in range(1, LARGE + 1))

    def checks(pages: list[dict[str, Any]], limit: int) -> None:
        found = [[each["external_id"] for each in page["collections"]] for page in pages]
        assert [name for page in found for name in page] == names
        assert len(pages) == -(-LARGE // limit)

    for limit in (1, 7):
        asked = {"source": source, "limit": limit}
        checks([page async for page in in_pages(aconn, COLLECTIONS, **asked)], limit)
    async with serving(db_url) as server:
        pages = walk(server, "list_collections", "collections", source=source, limit=1000)
        checks([page async for page in pages], 1000)


async def without(conn: AConn, external_id: str, source: UUID) -> None:
    """The collection and its items are gone from the catalog."""
    async with conn.transaction():
        await conn.execute("SET LOCAL session_replication_role = replica")
        await conn.execute(
            "DELETE FROM assets WHERE collection_id = "
            "(SELECT id FROM collections WHERE source_id = %s AND external_id = %s)",
            (source, external_id),
        )
        await conn.execute(
            "DELETE FROM collections WHERE source_id = %s AND external_id = %s",
            (source, external_id),
        )


async def gap_page(server: Server, **asked: Any) -> dict[str, Any]:
    answer = await ask(server, "list_gaps", written(asked))
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


@pytest.mark.parametrize("named", [False, True], ids=["every source", "one named"])
async def test_the_walk_goes_on_after_what_is_gone(db_url: str, aconn: AConn, named: bool) -> None:
    """The last collection of a page is deleted, then its source is removed. No row of another
    source is lost or given twice; of the removed one the rest comes only when it is named."""
    await identities(aconn)
    ids = {name: await add(aconn, name) for name in ("a", "b", "c", "d")}
    for name, source in ids.items():
        await fill(aconn, source, 0 if name == "c" else 9)
    asked: dict[str, Any] = {"limit": 4, **({"source": ids["b"]} if named else {})}
    whole = await expected(aconn, "b" if named else None)
    async with serving(db_url) as server:
        given: Rows = []
        after: dict[str, Any] = {}
        while not given or given[-1][0] != "b" or len([row for row in given if row[0] == "b"]) < 3:
            page = await gap_page(server, **asked, **after)
            given += rows_of(page["sources"])
            after = {"after": page["next"]}
        assert given == whole[: len(given)]
        assert page["next"].startswith(f"{ids['b']}.")
        assert given[-1][1] is not None
        await without(aconn, given[-1][1], ids["b"])
        page = await gap_page(server, **asked, **after)
        assert rows_of(page["sources"]) == whole[len(given) :][:4]

        async with aconn.transaction():
            await remove(aconn, ids["b"])
        rest = []
        while after["after"] is not None:
            page = await gap_page(server, **asked, **after)
            assert {each["state"] for each in page["sources"]} == {"removed" if named else "on"}
            rest += rows_of(page["sources"])
            after = {"after": page["next"]}
    left = whole[len(given) :]
    assert rest == (left if named else [row for row in left if row[0] != "b"])
    assert len(rest) > (3 if named else 9)


async def test_a_source_without_a_collection_is_the_place_of_a_page(
    db_url: str, aconn: AConn
) -> None:
    await identities(aconn)
    ids = [str(await add(aconn, name)) for name in ("a", "b", "c")]
    async with serving(db_url) as server:
        first = await gap_page(server, limit=1)
        assert (rows_of(first["sources"]), first["next"]) == ([("a", None)], ids[0])
        await remove(aconn, UUID(ids[0]))
        second = await gap_page(server, limit=1, after=ids[0])
        assert (rows_of(second["sources"]), second["next"]) == ([("b", None)], ids[1])
        last = await gap_page(server, limit=1, after=ids[1])
        assert (rows_of(last["sources"]), last["next"]) == ([("c", None)], None)
        assert await gap_page(server, limit=1, after=ids[2]) == {"sources": [], "next": None}
        # The items without a collection come first in a source.
        made = Catalog(aconn)
        source = UUID(ids[2])
        await made.item(source, await made.collection(source, "A"))
        await made.item(source)
        first = await gap_page(server, limit=1, source=ids[2])
        assert first["next"] == f"{ids[2]}.none"
        assert first["sources"][0]["collections"][0]["external_id"] is None
        last = await gap_page(server, limit=1, source=ids[2], after=first["next"])
        assert (rows_of(last["sources"]), last["next"]) == ([("c", "A")], None)


# --- by size --------------------------------------------------------------------------------------


async def longest(conn: AConn, count: int) -> UUID:
    """Collections with the longest names and external ids that the catalog's writer takes, of the
    character that is longest when it is written with an escape."""
    source = await add(conn, "\x01" * 4096)
    made = Catalog(conn)
    for number in range(count):
        collection = await made.collection(source, f"{number:04}" + "\x01" * 2044, "\x01" * 4096)
        await made.item(source, collection, state="failed", reason="A" * 100)
    return source


async def test_rows_of_the_greatest_length_end_a_page(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    await identities(aconn)
    source = await longest(aconn, 30)
    async with serving(db_url) as server:
        for tool, name in (("list_collections", "collections"), ("list_gaps", "sources")):
            sizes, given = [], 0
            async for page in walk(server, tool, name, source=source, limit=500):
                after = page["next"]
                rows = page[name] if name == "collections" else page[name][0]["collections"]
                given += len(rows)
                sizes.append((len(rows), after is None))
            assert given == 30
            assert len(sizes) > 3
            assert [last for _, last in sizes] == [False] * (len(sizes) - 1) + [True]
            answer = await ask(server, tool, f"source={source}&limit=500")
            assert ROW - 60 * 1024 < len(answer.content) <= ROW
        # One that is larger alone is given.
        monkeypatch.setattr(gap_page_calc, "MAX_BYTES", 1000)
        for tool, name in (("list_collections", "collections"), ("list_gaps", "sources")):
            pages = [page async for page in walk(server, tool, name, source=source, limit=500)]
            assert len(pages) == 30
        one = await ask(server, "get_collection", written(
            {"source": source, "collection": "0000" + "\x01" * 2044}
        ))  # fmt: skip
        assert 36 * 1024 < len(one.content) < 48 * 1024


STALLS = (
    "INSERT INTO extraction_stalls (revision_id, asset_id, selection, reason, attempts, first_at, "
    "last_at) SELECT current_revision_id, id, 's', 'blob_missing', 1, now(), now() FROM assets "
    "WHERE source_id = %(s)s"
)


async def test_the_pages_of_the_stalls(db_url: str, aconn: AConn) -> None:
    await identities(aconn)
    ids = [await add(aconn, name) for name in ("a", "b", "c")]
    for source in ids:
        await fill(aconn, source, LARGE // 3)
        await aconn.execute(STALLS.encode(), {"s": source})
    cursor = await aconn.execute(
        "SELECT r.revision_id::text, a.source_id FROM extraction_stalls r "
        "JOIN assets a ON a.id = r.asset_id ORDER BY r.revision_id"
    )
    stored = await cursor.fetchall()
    assert len(stored) == LARGE

    def checks(pages: list[dict[str, Any]], limit: int, rows: list[str]) -> None:
        assert [each["revision_id"] for page in pages for each in page["stalls"]] == rows
        assert len(pages) == -(-len(rows) // limit)

    every = [each for each, _ in stored]
    own = [each for each, source in stored if source == ids[1]]
    for limit in (1, 7):
        checks([page async for page in in_pages(aconn, STALLED, limit=limit)], limit, every)
        pages = in_pages(aconn, STALLED, limit=limit, source=ids[1])
        checks([page async for page in pages], limit, own)
    async with serving(db_url) as server:
        checks(
            [page async for page in walk(server, "list_stalls", "stalls", limit=500)], 500, every
        )
        pages = walk(server, "list_stalls", "stalls", limit=500, source=ids[1])
        checks([page async for page in pages], 500, own)

    async with serving(db_url) as server:
        first = (await ask(server, "list_stalls", "limit=7")).json()
        await aconn.execute("DELETE FROM extraction_stalls WHERE revision_id = %s",
                            (first["next"],))  # fmt: skip
        second = (await ask(server, "list_stalls", f"limit=7&after={first['next']}")).json()
        assert [each["revision_id"] for each in second["stalls"]] == every[7:14]


async def test_stalls_of_a_source_with_a_long_name(db_url: str, aconn: AConn) -> None:
    await identities(aconn)
    source = await add(aconn, "\u6587" * 1365)
    await fill(aconn, source, 500)
    await aconn.execute(STALLS.encode(), {"s": source})
    async with serving(db_url) as server:
        found: set[str] = set()
        after = ""
        while True:
            answer = await ask(server, "list_stalls", f"limit=500{after}")
            page = answer.json()
            assert len(answer.content) <= ROW
            found |= {each["revision_id"] for each in page["stalls"]}
            if page["next"] is None:
                break
            assert len(answer.content) > ROW - 9 * 1024
            after = f"&after={page['next']}"
        assert len(found) == 500


# --- criterion 6 ----------------------------------------------------------------------------------


async def test_a_page_is_one_snapshot(
    db_url: str, aconn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What commits after the operator check is in no number of the page, and in the next."""
    await identities(aconn)
    made = Catalog(aconn)
    source = await add(aconn, "wiki")
    collection = await made.collection(source, "A")
    await made.item(source, collection)
    real = operator_access.confirm_operator
    changed = asyncio.Event()

    async def then_change(conn: Any, name: str) -> None:
        await real(conn, name)
        if not changed.is_set():
            changed.set()
            async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as other:
                await Catalog(other).item(source, collection)
                await other.execute("UPDATE collections SET retired_at = now()")

    async with serving(db_url) as server:
        for tool in ("list_gaps", "list_collections", "get_collection"):
            await aconn.execute("UPDATE collections SET retired_at = NULL")
            changed.clear()
            asked: dict[str, Any] = {"source": source}
            if tool == "get_collection":
                asked["collection"] = "A"
            before = (await ask(server, tool, written(asked))).json()
            monkeypatch.setattr(operator_access, "confirm_operator", then_change)
            during = (await ask(server, tool, written(asked))).json()
            assert changed.is_set()
            monkeypatch.setattr(operator_access, "confirm_operator", real)
            assert during == before, tool
            after = (await ask(server, tool, written(asked))).json()
            assert after != before, tool
            if tool == "list_gaps":
                old, new = (each["sources"][0]["collections"][0] for each in (before, after))
                assert (old["total"], old["retired"]) == (1, False)
                assert (new["total"], new["retired"]) == (2, True)
