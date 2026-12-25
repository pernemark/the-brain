"""An item whose stored content is lost heals with the next reconcile (``docs/work/M12-93.md``
criteria 1 to 3), and what does not.

Real PostgreSQL, OpenSearch and object store, with the real ``sync``, ``reconcile``, ``extract`` and
``index`` handlers and the bucket check; the source is the fake connector. Objects are removed and
damaged behind the adapter's back. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from brain.core.content_store import ContentIntegrityError
from brain.extraction import Excerpt, NoExcerpt, text_for
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.engine_support import Rig, make_rig
from tests.extraction.job_support import document
from tests.search.lost_support import LostWorld
from tests.search.test_lost_result import NoAnswer, purge_of

pytestmark = pytest.mark.anyio

BOUNDS: dict[str, Any] = {
    "limit": 1000, "max_failures": 10, "max_result_bytes": 10**6, "max_source_bytes": 10**6
}  # fmt: skip
LOST = NoExcerpt("source_lost")
TEXT = document("heron")
"""What the source gives; the adapter of the tests makes the one line ``heron`` of it."""


@pytest.fixture
def url() -> Iterator[str]:
    with temporary_database(services.database_url()) as made:
        yield made


@dataclass
class Healing:
    """One item ``a`` of a source, on the store and the index of this test alone."""

    rig: Rig
    world: LostWorld

    async def content_hash(self) -> str:
        return await self.world.source_hash((await self.rig.asset("a"))[0])

    async def jobs(self) -> None:
        """What a sync or a reconcile that succeeded starts."""
        await self.world.heal(self.rig.source_id)

    async def reconcile(self) -> dict[str, Any]:
        """The run's counts, with the items that it fetched as ``requests``."""
        self.rig.connector.fetched.clear()
        await self.rig.reconcile()
        _, status, counts = (await self.rig.runs())[-1]
        assert status == "succeeded"
        return counts | {"requests": list(self.rig.connector.fetched)}

    async def read(self) -> str | NoExcerpt:
        """The item's whole text, as a read gives it."""
        revision = (await self.rig.asset("a"))[3]
        async with self.world.connect() as conn:
            found = await text_for(conn, self.world.blobs, revision, None, **BOUNDS)
        return found.text if isinstance(found, Excerpt) else found

    async def is_whole(self) -> bool:
        """The object is there, the item can be read and seen, and its text finds it."""
        asset = (await self.rig.asset("a"))[0]
        try:
            stored = await self.world.blobs.get(await self.content_hash())
        except ContentIntegrityError:
            return False
        assert stored == TEXT
        assert await self.read() == TEXT.decode()
        assert await self.rig.sees("a")
        return await self.world.found("heron") == {str(asset)}

    async def stalls(self) -> list[tuple[Any, ...]]:
        return await self.world.rows("SELECT reason, attempts FROM extraction_stalls")

    async def lost_sources(self) -> int:
        """The bucket check: how many rows of lost sources it deleted."""
        report = await self.world.bucket_check()
        assert report.refused == ()
        return report.counts.lost_sources


@pytest.fixture
async def healing(url: str, tmp_path: Path) -> AsyncIterator[Healing]:
    world = LostWorld(url, tmp_path / "secrets")
    try:
        async with make_rig(url) as rig:
            rig.env = dataclasses.replace(rig.env, store=world.blobs)
            rig.add("a", TEXT)
            await rig.sync()
            yield Healing(rig, world)
    finally:
        world.backdoor.drop_bucket()
        await world.drop_indexes()


# --- criterion 1: the item still has to be extracted ----------------------------------------------


@pytest.mark.parametrize("how", ["blob_missing", "blob_damaged"])
async def test_a_stalled_item_heals_with_one_reconcile(healing: Healing, how: str) -> None:
    """Red on main. Mutation: the stalls left out."""
    content_hash = await healing.content_hash()
    if how == "blob_missing":
        healing.world.remove(content_hash)
    else:
        healing.world.damage(content_hash)
    await healing.jobs()
    assert await healing.stalls() == [(how, 1)]
    assert await healing.read() == LOST
    assert await healing.world.found("heron") == set()

    counts = await healing.reconcile()
    await healing.jobs()

    assert counts == {"content_lost": 1, "changed": 1, "fetched": 1, "requests": ["a"]}
    assert await healing.stalls() == []
    assert await healing.is_whole()
    assert await healing.reconcile() == {"requests": []}


# --- criterion 2: the item was extracted before ---------------------------------------------------


async def test_an_extracted_item_heals_after_the_bucket_check(healing: Healing) -> None:
    """Red on main. Mutation: the missing row left out."""
    await healing.jobs()
    assert await healing.is_whole()
    content_hash = await healing.content_hash()
    healing.world.remove(content_hash)
    assert await healing.lost_sources() == 0  # the object was put just now
    assert await healing.reconcile() == {"requests": []}
    await healing.world.age(content_hash)
    assert await healing.lost_sources() == 1
    assert await healing.read() == LOST
    await healing.jobs()
    assert await healing.stalls() == []  # nothing has to be extracted

    counts = await healing.reconcile()

    assert (counts["content_lost"], counts["requests"]) == (1, ["a"])
    assert await healing.read() == TEXT.decode()
    await healing.jobs()
    assert await healing.is_whole()
    assert await healing.reconcile() == {"requests": []}


async def test_a_damaged_object_of_an_extracted_item_waits_for_the_operator(
    healing: Healing,
) -> None:
    """Nothing in the database tells of it. The operator deletes the object and runs the check."""
    await healing.jobs()
    content_hash = await healing.content_hash()
    healing.world.damage(content_hash)
    await healing.world.age(content_hash)
    assert await healing.lost_sources() == 0
    await healing.jobs()
    assert await healing.reconcile() == {"requests": []}
    assert await healing.read() == LOST

    healing.world.remove(content_hash)
    assert await healing.lost_sources() == 1
    counts = await healing.reconcile()
    await healing.jobs()

    assert (counts["content_lost"], counts["requests"]) == (1, ["a"])
    assert await healing.is_whole()


async def test_a_lost_result_and_a_lost_source_heal_without_the_bucket_check(
    healing: Healing,
) -> None:
    """The index job meets the lost result (M12-92), so the item has to be extracted again, and
    the extraction meets the lost source."""
    await healing.world.extract(healing.rig.source_id)
    asset = (await healing.rig.asset("a"))[0]
    healing.world.remove(await healing.world.result_hash(asset))
    healing.world.remove(await healing.content_hash())
    await healing.world.run(healing.rig.source_id)
    await healing.jobs()
    assert await healing.stalls() == [("blob_missing", 1)]

    assert (await healing.reconcile())["requests"] == ["a"]
    await healing.jobs()

    assert await healing.stalls() == []
    assert await healing.is_whole()


# --- criterion 3: an item that came back ----------------------------------------------------------


async def test_an_item_that_came_back_heals_after_the_late_delete_of_a_purge(
    healing: Healing,
) -> None:
    rig, world = healing.rig, healing.world
    await healing.jobs()
    asset, content_hash = (await rig.asset("a"))[0], await healing.content_hash()
    rig.backend.delete("a")
    await rig.sync()
    await healing.jobs()
    for stored in await world.ledger():
        await world.age(stored)
    late = NoAnswer(world.store_settings(world.bucket), world.connect)
    late.held = content_hash
    await purge_of(world, asset, late)
    assert await world.rows("SELECT count(*) FROM asset_revisions") == [(0,)]

    rig.add("a", TEXT)
    await rig.sync()
    assert await healing.content_hash() == content_hash
    world.remove(content_hash)  # the purge's request lands now, after the put
    await healing.jobs()
    assert await healing.stalls() == [("blob_missing", 1)]
    assert await world.found("heron") == set()

    assert (await healing.reconcile())["content_lost"] == 1
    await healing.jobs()

    assert await healing.stalls() == []
    assert await healing.is_whole()
