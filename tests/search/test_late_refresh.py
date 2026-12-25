"""A late update of the permission fields, which has no version (M12-75 criterion 3). Real
PostgreSQL and OpenSearch, synthetic data."""

from __future__ import annotations

import psycopg
import pytest

from brain.search.bulk_calc import Action
from brain.search.opensearch_client import OpenSearchClient
from tests.search import late_support as late
from tests.search import query_support as q
from tests.search import rebuild_support as r
from tests.search.support import ALICE, BOB, World, lines

pytestmark = pytest.mark.anyio

FIELDS = {"perm_terms", "perm_evidence", "perm_fresh_until"}


async def finds(world: World, source: object, who: str) -> int:
    subject = q.alice() if who == ALICE else q.bob()
    return len((await q.find(world, "needle", source, who=subject)).hits)  # type: ignore[arg-type]


async def test_a_late_refresh_changes_permission_fields_only(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("needle words"), title="A")
    await world.run(source)
    await world.grant(asset, (ALICE,))
    held = late.Held()
    async with late.lost(world, source, world.run(source, None, held), held.gate) as task:
        await world.grant(asset, (BOB,))
        await world.run(source)
        ((id_, before),) = (await world.documents()).items()
        entries = await world.entries()
        assert (await finds(world, source, ALICE), await finds(world, source, BOB)) == (0, 1)
    ((same, after),) = (await world.documents()).items()
    assert same == id_
    assert isinstance(task.exception(), psycopg.OperationalError)
    assert {name for name in before | after if before.get(name) != after.get(name)} == FIELDS
    assert await world.entries() == entries
    # Alice's terms are back in the index, and the catalog refuses her all the same.
    assert (await finds(world, source, ALICE), await finds(world, source, BOB)) == (0, 0)
    await world.grant(asset, (BOB,))
    await world.run(source)
    ((_, mended),) = (await world.documents()).items()
    assert mended["perm_terms"] == before["perm_terms"]
    assert (await finds(world, source, ALICE), await finds(world, source, BOB)) == (0, 1)
    assert (await r.check(world)).state == "ok"


async def test_a_write_over_a_document_that_was_refreshed_1000_times(world: World) -> None:
    """Mutation: a sequence with steps of one."""
    source = await world.source()
    asset = await world.add(source, "a", lines("needle words"))
    await world.run(source)
    ((id_, version),) = (await late.versions(world)).items()
    client = OpenSearchClient(world.settings)
    try:
        updates = [Action("update", id_, {"perm_fresh_until": n}) for n in range(1000)]
        assert await client.bulk(await world.index(), updates) == set()
    finally:
        await client.aclose()
    assert (await late.versions(world))[id_] == version + 1000
    await late.set_title(world, asset, "after")
    await world.run(source)
    assert [document["title"] for document in await world.of(asset)] == ["after"]
