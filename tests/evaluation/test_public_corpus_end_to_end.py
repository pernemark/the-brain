"""M11-2, criteria 3 and 7: the whole public corpus through the five real connectors, from an empty
catalog, against real PostgreSQL, the object store, OpenSearch, Zoekt and Tika, and read back."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from brain.evaluation.command_config import load_manifest
from tests.evaluation.personal_data import findings
from tests.evaluation.public_fakes import CORPUS, access, restricted_titles
from tests.evaluation.public_world import World, public_world

pytestmark = pytest.mark.anyio


async def _read(http: httpx.AsyncClient, token: str, asset: UUID) -> tuple[str, str] | None:
    """The link and the whole text of ``asset`` as ``token``'s caller gets them, or ``None``."""
    params: dict[str, str] = {}
    text = ""
    while True:
        response = await http.get(
            f"/read/{asset}", params=params, headers={"Authorization": f"Bearer {token}"}
        )
        if response.status_code == 404:
            assert not params
            return None
        assert response.status_code == 200
        body = response.json()
        # A source that was not read whole, or a part that is missing, would be a warning here.
        assert (body["status"], body["warnings"], body["missing"]) == ("ok", [], []), asset
        (result,) = body["results"]
        assert result["warnings"] == [], asset
        link = result["citation"]["link"]
        text += result["content"]
        if body["next"] is None:
            return link, text
        params = {"start": str(body["next"]), "revision": result["citation"]["revision"]}


async def _assets(world: World) -> list[UUID]:
    async with await psycopg.AsyncConnection.connect(world.url) as conn:
        rows = await (await conn.execute("SELECT id FROM assets ORDER BY id")).fetchall()
    return [row[0] for row in rows]


async def _search(http: httpx.AsyncClient, token: str, query: str) -> set[str]:
    response = await http.get(
        "/search",
        params={"query": query, "limit": "20"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    assert body["warnings"] == []
    return {result["citation"]["link"] for result in body["results"]}


def _named_part(links: frozenset[str]) -> set[str]:
    """The links of what ``access.toml`` closes to ``intern``, from the records themselves."""
    closed = access()
    pages = [json.loads(p.read_text(encoding="utf-8")) for p in (CORPUS / "confluence").iterdir()]
    ids = set(closed["restricted_pages"])
    ids |= {p["id"] for p in pages if ids & set(p["ancestors"])}
    assert len(ids) > 1
    ends = tuple(f"pageId={ident}" for ident in ids)
    keys = tuple(f"/browse/{key}" for key in closed["restricted_issues"])
    assert closed["restricted_file_share"] is True
    return {
        link
        for link in links
        if link.endswith(ends)
        or link.split("?")[0].endswith(keys)
        or link.startswith("https://files.example.test/")
    }


async def test_the_corpus_is_read_back_whole_and_the_closed_part_stays_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = load_manifest(CORPUS / "manifest.toml")
    closed = _named_part(manifest.links)
    async with public_world(monkeypatch) as world:
        await world.sync("web", "files", "github", "confluence", "jira")
        planner, intern = world.tokens["planner"], world.tokens["intern"]
        assets = await _assets(world)
        async with httpx.AsyncClient(base_url=world.address, timeout=60) as http:
            seen: dict[str, set[str]] = {"planner": set(), "intern": set()}
            left_in: dict[str, list[str]] = {}
            for asset in assets:
                found = await _read(http, planner, asset)
                assert found is not None, asset
                link, text = found
                seen["planner"].add(link)
                if hits := findings(text):
                    left_in[link] = hits
                if (other := await _read(http, intern, asset)) is not None:
                    seen["intern"].add(other[0])

            assert left_in == {}
            assert len(assets) == len(manifest.links)
            assert seen["planner"] == manifest.links
            assert closed
            assert seen["intern"] == manifest.links - closed

            titles = [*sorted(restricted_titles())[:6], "behandling av personopplysninger"]
            found_by_planner: set[str] = set()
            for title in titles:
                found_by_planner |= await _search(http, planner, title) & closed
                assert not await _search(http, intern, title) & closed, title
            assert found_by_planner
