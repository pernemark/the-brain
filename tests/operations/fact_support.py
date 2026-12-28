"""Harness of the operator's facts (M13-20): a catalog made with SQL, and one question asked of a
command, of its route and of its tool. Synthetic data only; real PostgreSQL."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any, Final
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx

from brain.operations import database_roles, gaps, operator_identity, retire
from tests.mcp.support import Told
from tests.operations.mcp_support import IDENTITIES, Server
from tests.operations.onboard_support import Desk
from tests.operations.support import NOW, AConn

ROUTES: Final = {
    "list_gaps": "/api/gaps",
    "list_collections": "/api/collections",
    "get_collection": "/api/collection",
    "get_operator": "/api/operator",
    "check_database_roles": "/api/database-roles",
    "list_stalls": "/api/stalls",
}
HASH = "ab" * 32


class Catalog:
    """Rows of one catalog, written as an engine would leave them."""

    def __init__(self, conn: AConn) -> None:
        self.conn = conn

    async def one(self, query: str, *values: Any) -> Any:
        cursor = await self.conn.execute(query.encode(), values)
        row = await cursor.fetchone()
        assert row is not None
        return row[0]

    async def collection(
        self, source: UUID, external_id: str, name: str = "", *, retired: bool = False
    ) -> UUID:
        found = await self.one(
            "INSERT INTO collections (source_id, external_id, name, retired_at) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            *(source, external_id, name or external_id, NOW if retired else None),
        )
        return UUID(str(found))

    async def item(
        self,
        source: UUID,
        collection: UUID | None = None,
        *,
        state: str | None = "indexed",
        reason: str | None = None,
        crawl: str | None = "fetched",
        outcome: str | None = "extracted",
        failure: str = "corrupt",
        entry: str | None = "current",
        incomplete: str | None = None,
        evidence: str | None = "known",
        deleted: bool = False,
        pages: int | None = None,
    ) -> tuple[UUID, UUID | None]:
        """An item and its current revision (None without ``crawl``). ``entry``: the index holds
        the ``current`` revision, an ``old`` one, or none. ``pages``: what the record counts of
        pages that gave no text."""
        name = f"item-{uuid4().hex}"
        asset = await self.one(
            "INSERT INTO assets (source_id, collection_id, external_id, path, title, deleted_at) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            *(source, collection, name, f"docs/{name}", name, NOW if deleted else None),
        )
        if state is not None:
            await self.conn.execute(
                "INSERT INTO coverage_items VALUES (%s, %s, %s, %s, %s, now())",
                (asset, source, collection, state, reason),
            )
        if evidence is not None:
            await self.conn.execute(
                "WITH made AS (INSERT INTO permission_evidence (asset_id, status, read_at) "
                "VALUES (%s, %s, now()) RETURNING id, asset_id) UPDATE assets a "
                "SET current_evidence_id = made.id FROM made WHERE a.id = made.asset_id",
                (asset, evidence),
            )
        if crawl is None:
            return asset, None
        old = await self._revision(asset, crawl) if entry == "old" else None
        revision = await self._revision(asset, crawl)
        await self.conn.execute(
            "UPDATE assets SET current_revision_id = %s WHERE id = %s", (revision, asset)
        )
        if outcome is not None:
            await self._extraction(asset, revision, outcome, failure, pages)
        if entry is not None:
            await self.conn.execute(
                "INSERT INTO search_index_entries (asset_id, source_id, revision_id, meta_digest, "
                "terms_layout, index_name, chunks, reason, indexed_at) "
                "VALUES (%s, %s, %s, sha256(''), 'v1', 'synthetic', 1, %s, now())",
                (asset, source, old or revision, incomplete),
            )
        return asset, revision

    async def _revision(self, asset: UUID, crawl: str) -> UUID:
        found = await self.one(
            "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status, "
            "reason) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            *(asset, uuid4().hex, HASH if crawl == "fetched" else None, crawl),
            None if crawl == "fetched" else "FetchBroke",
        )
        return UUID(str(found))

    async def _extraction(
        self, asset: UUID, revision: UUID, outcome: str, failure: str, pages: int | None
    ) -> None:
        record = None
        if outcome != "no_extractor":
            good = outcome == "extracted"
            record = await self.one(
                "INSERT INTO extractions (content_hash, media_type, extractor, extractor_version, "
                "status, reason, result_hash, pages_without_text) "
                "VALUES (%s, 'text/plain', %s, '1', %s, %s, %s, %s) RETURNING id",
                *(HASH, uuid4().hex, outcome, None if good else failure),
                *(HASH if good else None, pages),
            )
        await self.conn.execute(
            "INSERT INTO revision_extractions (revision_id, asset_id, selection, outcome, "
            "extraction_id) VALUES (%s, %s, 'synthetic', %s, %s)",
            (revision, asset, outcome, record),
        )

    async def stall(
        self, item: tuple[UUID, UUID | None], reason: str = "blob_missing", attempts: int = 1
    ) -> UUID:
        """The revision of ``item`` is set aside."""
        asset, revision = item
        assert revision is not None
        await self.conn.execute(
            "INSERT INTO extraction_stalls (revision_id, asset_id, selection, reason, extractor, "
            "attempts, first_at, last_at) VALUES (%s, %s, 'synthetic', %s, %s, %s, %s, %s)",
            (
                *(revision, asset, reason),
                "adapter-of-a-service" if reason == "service_unavailable" else None,
                *(attempts, NOW, NOW + timedelta(minutes=attempts)),
            ),
        )
        return revision

    async def finished(self, source: UUID, *, partial: bool = False) -> None:
        await self.conn.execute(
            "INSERT INTO coverage_sources VALUES (%s, %s, %s)", (source, partial, NOW)
        )


def written(arguments: dict[str, Any]) -> str:
    """The query for the arguments of a tool."""
    shown = {True: "true", False: "false"}
    return urlencode(
        {key: shown[each] if type(each) is bool else each for key, each in arguments.items()}
    )


async def ask(
    server: Server, tool: str, query: str = "", token: str | None = None
) -> httpx.Response:
    """The tool's route, with the console's token."""
    return await server.console.get(f"{ROUTES[tool]}?{query}", token)


async def same(server: Server, tool: str, **arguments: Any) -> Any:
    """What the route and the tool give, the one the text of the other."""
    answer = await ask(server, tool, written(arguments))
    told = await server.call(tool, arguments)
    assert told == Told(answer.content.decode("ascii"), answer.status_code != 200)
    assert answer.headers["content-type"] == "application/json"
    return answer.json()


async def walk(server: Server, tool: str, name: str, **arguments: Any) -> AsyncIterator[Any]:
    """Every page over the route, from the first on; ``name`` is the list in it."""
    after: dict[str, Any] = {}
    while True:
        answer = await ask(server, tool, written({**arguments, **after}))
        assert answer.status_code == 200, answer.text
        found = answer.json()
        assert found[name]
        yield found
        if found["next"] is None:
            return
        after = {"after": found["next"]}


class Commands:
    """The commands in the process, on the database and with the settings of ``desk``."""

    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        desk.setting("operator_identities", json.dumps(IDENTITIES))

    async def lines(self, main: Any, *argv: str) -> list[str]:
        self.desk.capsys.readouterr()
        code = await asyncio.to_thread(main, argv)
        out, err = self.desk.capsys.readouterr()
        assert code in (0, 3), err
        return [str(line) for line in out.split("\n")[:-1]]

    async def json(self, main: Any, *argv: str) -> Any:
        (line,) = await self.lines(main, *argv, "--json")
        return json.loads(line)

    async def gaps(self, *argv: str) -> Any:
        return await self.json(gaps.main, *argv)

    async def retire(self, *argv: str) -> Any:
        return await self.json(retire.main, *argv)

    async def operator(self, *argv: str) -> Any:
        return await self.json(operator_identity.main, *argv)

    async def roles(self, prefix: str) -> list[str]:
        """What the check prints, a line for each difference."""
        found = await self.lines(database_roles.main, "check", "--prefix", prefix)
        return [] if found == ["no difference"] else found
