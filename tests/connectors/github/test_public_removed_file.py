"""M11-2 decision 8, the M05 "done when" on the recording of a public organisation: it syncs, a file
is read at a commit, and a file that a later commit removed is marked as the connector marks it.

The connector marks it deleted, and a deleted item answers ``read`` like one that never was: 404,
with a revision or without. It is not ``revision_unavailable``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from tests.connectors.github.org_fake import ALPHA
from tests.connectors.github.org_git import point
from tests.evaluation.public_world import World, public_world

pytestmark = pytest.mark.anyio

WEB = "https://github.com/apache/maven-resolver"


async def _asset(world: World, path: str) -> tuple[UUID, bool]:
    """The asset of the repository's file ``path``, and whether it is marked deleted."""
    query = "SELECT id, deleted_at IS NOT NULL FROM assets WHERE path = %s"
    async with await psycopg.AsyncConnection.connect(world.url) as conn:
        cursor = await conn.execute(query, (f"apache/maven-resolver/{path}",))
        ((asset, deleted),) = await cursor.fetchall()
    return asset, deleted


async def _read(world: World, asset: UUID, **params: str) -> tuple[int, dict[str, Any]]:
    headers = {"Authorization": f"Bearer {world.tokens['planner']}"}
    async with httpx.AsyncClient(base_url=world.address, timeout=60) as http:
        response = await http.get(f"/read/{asset}", params=params, headers=headers)
    return response.status_code, response.json() if response.status_code == 200 else {}


async def test_a_file_is_read_at_a_commit_and_a_removed_one_is_marked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with public_world(monkeypatch) as world:
        removed_path, first, head = world.git.removed, world.git.first, world.git.head
        await world.sync("github")

        kept, _ = await _asset(world, "README.md")
        removed, deleted = await _asset(world, removed_path)
        assert not deleted
        status, body = await _read(world, removed)
        assert (status, body["status"]) == (200, "ok")
        citation = body["results"][0]["citation"]
        assert citation["link"] == f"{WEB}/blob/{first}/{removed_path}"
        assert body["results"][0]["content"]
        pinned = citation["revision"]
        assert (await _read(world, removed, revision=pinned))[1]["status"] == "ok"

        point(world.git.remotes.paths[ALPHA], head)
        world.git.model.touch()
        await world.sync("github")

        assert await _asset(world, removed_path) == (removed, True)
        assert (await _read(world, removed))[0] == 404
        assert (await _read(world, removed, revision=pinned))[0] == 404
        status, body = await _read(world, kept)
        assert (status, body["status"]) == (200, "ok")
        # An unchanged file keeps the commit it was read at, and that commit still holds it.
        assert body["results"][0]["citation"]["link"] == f"{WEB}/blob/{first}/README.md"
        async with await psycopg.AsyncConnection.connect(world.url) as conn:
            query = "SELECT canonical_url FROM assets WHERE canonical_url LIKE %s"
            found = await (await conn.execute(query, (f"{WEB}/commit/%",))).fetchall()
        assert (f"{WEB}/commit/{head}",) in found
