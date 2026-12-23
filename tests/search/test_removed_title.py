"""A title removed at the source is in no answer after the next index job (``docs/work/M12-23.md``
criterion 6).

The real ``sync`` and index handlers on real PostgreSQL and OpenSearch, a real Zoekt with nothing in
it, the fake connector and store, and the app: ``GET /search``, ``GET /related`` and a read of the
item. Synthetic data only; the old title is a canary. Extraction is written as its job does.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core.connector_api import FetchedItem
from brain.extraction.anchors import LineAnchor
from brain.relationships import store
from brain.relationships.claims import Claim, RevisionRef
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.read_support import ASSET, Reads, pool_settings, reads_app
from tests.core.engine_support import Rig, make_rig
from tests.core.text_support import Scripted
from tests.search.combined_support import Both
from tests.search.support import lines

pytestmark = pytest.mark.anyio

CANARY = "OLDTITLECANARY"
DOC, PLAIN, HUB = "doc", "plain", "hub"  # titled at first; never titled; links to the two
TEXT = {DOC: "the needle of a page", PLAIN: "the needle of another", HUB: "links"}


def title_of(rig: Rig, text: str) -> None:
    """``fetch`` gives ``DOC`` the title ``text`` and no item any other."""
    connector = rig.connector
    assert isinstance(connector, Scripted)

    def edit(found: FetchedItem) -> FetchedItem:
        return dataclasses.replace(found, title=text if found.ref.external_id == DOC else "")

    connector.edit_fetched = edit


def key(item: str) -> str:
    return f"url:https://example.invalid/{item}"


async def ref(rig: Rig, item: str) -> RevisionRef:
    row = await rig.asset(item)
    return RevisionRef(row[0], row[3])


async def answers(reads: Reads, who: str, assets: dict[str, UUID]) -> dict[str, Any]:
    """Every answer ``who`` gets that could name ``DOC``; ``read`` is the status alone if 404."""
    token = reads.token("user", who)

    async def get(path: str, **params: str) -> Any:
        response = await reads.get(path, token, params=params)
        assert response.status_code in (200, 404), response.text
        return response.json() if response.status_code == 200 else 404

    return {
        "by the title": await get("/search", query=CANARY),
        "by the text": await get("/search", query="needle"),
        "read": await get(ASSET.format(assets[DOC])),
        "related": await get(f"/related/{assets[HUB]}"),
        "related of it": await get(f"/related/{assets[DOC]}"),
    }


def named(body: Any, asset: UUID) -> list[tuple[str | None, str]]:
    """The title and path of ``asset`` in an answer."""
    return [(r["title"], r["path"]) for r in body["results"] if r["asset"] == str(asset)]


async def test_a_removed_title_is_found_and_shown_nowhere(both: Both, tmp_path: Path) -> None:
    """Mutations: fall back to the change's title; keep ``coalesce``."""
    world = both.world
    settings = pool_settings(
        world.connect.url,
        tmp_path,
        search_url=world.url,
        search_index=world.alias,
        zoekt_url=both.code.zoekt_url,
    )
    async with make_rig(world.connect.url, connector_cls=Scripted) as rig:
        for item in (DOC, PLAIN):
            rig.add(item, TEXT[item].encode(), "g")
        rig.add(HUB, TEXT[HUB].encode(), "g", "h")
        title_of(rig, CANARY)
        await rig.sync()
        refs = {item: await ref(rig, item) for item in TEXT}
        assets = {item: made.asset_id for item, made in refs.items()}
        for item, made in refs.items():
            await world.link(made.asset_id, made.revision_id, lines(TEXT[item]), "extracted")
        async with world.connect() as conn:
            claims = [
                Claim(assets[HUB], "links_to", key(item), assets[item], LineAnchor(1, 1), "link")
                for item in (DOC, PLAIN)
            ]
            await store.record(conn, refs[HUB], frozenset({"link"}), claims)
        await both.index(rig.source_id)

        people = FakeMappingProvider(
            direct={"gus": [rig.principal("g")], "hal": [rig.principal("h")]}
        )
        reads = reads_app(settings, mapping=people)
        async with reads.app.router.lifespan_context(reads.app):
            before = await answers(reads, "gus", assets)
            shown = (CANARY, f"docs/{DOC}.txt")
            for how in ("by the title", "by the text", "related", "related of it"):
                assert named(before[how], assets[DOC]) == [shown], how
            assert before["read"]["asset"]["title"] == CANARY
            assert CANARY not in json.dumps(await answers(reads, "hal", assets))

            # The source removes the title and opens both items to ``h``, at the same revision.
            title_of(rig, "")
            for item in (DOC, PLAIN):
                rig.backend.items[item].principals = (rig.principal("h"),)
                rig.backend.change(item, TEXT[item].encode())
            await rig.sync()
            assert await ref(rig, DOC) == refs[DOC]
            await both.index(rig.source_id)

            after = await answers(reads, "hal", assets)
            assert CANARY not in json.dumps(after)
            assert after["by the title"]["results"] == []
            for how in ("by the text", "related"):
                assert named(after[how], assets[DOC]) == [(None, f"docs/{DOC}.txt")], how
                assert named(after[how], assets[PLAIN]) == [(None, f"docs/{PLAIN}.txt")], how
            assert after["read"]["asset"]["title"] is None
            assert named(after["related of it"], assets[DOC]) == [(None, f"docs/{DOC}.txt")]
            assert CANARY not in json.dumps(await answers(reads, "gus", assets))

    stored = await world.documents()
    assert CANARY not in json.dumps(stored)
    for item in (DOC, PLAIN):
        assert [found["title"] for found in await world.of(assets[item])] == [f"{item}.txt"]
