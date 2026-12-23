"""What an answer shows of a visible item is the catalog's (M08-7 criterion 3). SYNTHETIC DATA."""

from __future__ import annotations

import pytest

from brain.permissions.views import VisibleAsset
from brain.search.combined_results import SearchHit
from tests.search import query_support as q
from tests.search.combined_support import Both
from tests.search.leak.canaries import WORD, canary, everything, leaks
from tests.search.leak.oracle import by, variants
from tests.search.leak.world import build

pytestmark = pytest.mark.anyio


async def test_the_title_and_path_are_never_those_of_the_index(both: Both) -> None:
    """The document of a visible item says something else than the catalog, which is what a caller
    sees of an item between a rename and the next index job."""
    world = await build(both, "both")
    marks = [canary("title"), canary("path")]
    documents = await both.world.documents()
    lying = {
        f"{asset}:0": {
            **documents[f"{asset}:0"],
            "title": f"{WORD} {marks[0]}",
            "path": f"{marks[1]}/{WORD}",
        }
        for asset in world.visible
    }
    await q.put(both.world, await both.world.index(), lying)
    held = await both.world.documents()
    assert all(held[key]["title"] == lying[key]["title"] for key in lying)

    rows = await both.world.rows(
        "SELECT id, source_id, collection_id, path, title, canonical_url, current_revision_id "
        "FROM assets WHERE id = ANY(%s)",
        world.visible,
    )
    catalog = {row[0]: VisibleAsset(*row) for row in rows}
    assert len({row.canonical_url for row in catalog.values()}) == len(world.visible)
    for name in variants("both"):
        if name.startswith("code") or "some usable" in name:
            continue
        asked = await by(both, name, *world.sources)
        assert sorted(asked.ids) == sorted(world.visible), name
        assert leaks(everything(asked.value), marks) == [], name
        shown = [
            hit.facts.asset if isinstance(hit, SearchHit) else hit.asset for hit in asked.value.hits
        ]
        assert shown == [catalog[asset] for asset in asked.ids], name
