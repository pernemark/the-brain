"""M07-13 criterion 7: the purge takes every part of a large result, and no part that is in use.
The command's own run on real PostgreSQL, S3 and OpenSearch, the parts made by the real ``extract``
job. All content is synthetic; ``CANARY`` marks what a purge must take away."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

from brain.extraction import parts_store
from brain.extraction.excerpt_calc import Excerpt
from brain.extraction.parts_excerpt import parts_excerpt_for
from brain.extraction.records import RevisionExtraction, any_extraction_for
from tests.operations.purge_support import CANARY, PurgeWorld, purge_world

pytestmark = pytest.mark.anyio

ITEM, KEPT, TWIN = "large", "kept", "twin"
_REVISION = (
    "SELECT a.current_revision_id FROM assets a WHERE a.external_id = %s AND a.deleted_at IS NULL"
)


def large(mark: str) -> str:
    """A text whose stored result is over 1 MiB, the mark all through it."""
    paragraph = (mark + " word word word word. ") * 100
    return "# Large\n\n" + f"{paragraph}\n\n" * 600


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


async def filled(world: PurgeWorld, **items: str) -> None:
    for item, text in items.items():
        world.put(item, text)
    await world.hold.rig.sync()
    await world.work("extract")


async def record_of(world: PurgeWorld, item: str) -> RevisionExtraction:
    ((revision,),) = await world.rows(_REVISION, item)
    async with await psycopg.AsyncConnection.connect(world.url) as conn:
        found = await any_extraction_for(conn, revision)
    assert found is not None
    return found


async def parts(world: PurgeWorld, extraction_id: UUID | None = None) -> list[str]:
    """The hashes of the parts, of one record or of all."""
    found = await world.rows(
        "SELECT part_hash FROM extraction_parts WHERE %s::uuid IS NULL OR extraction_id = %s",
        extraction_id,
        extraction_id,
    )
    return [row[0] for row in found]


def held(world: PurgeWorld, hashes: list[str]) -> list[str]:
    """Those of the hashes that the bucket holds."""
    keys = list(world.objects())
    return [each for each in hashes if any(each in key for key in keys)]


def marked(world: PurgeWorld) -> int:
    return sum(CANARY.encode() in data for data in world.objects().values())


async def text_of(world: PurgeWorld, record: RevisionExtraction) -> str | None:
    async with await psycopg.AsyncConnection.connect(world.url) as conn:
        got = await parts_excerpt_for(
            conn, world.env.store, record, None, limit=100, max_failures=0
        )
    return got.text if isinstance(got, Excerpt) else None


async def delete(world: PurgeWorld, item: str) -> None:
    world.hold.rig.backend.delete(item)
    await world.hold.rig.sync()


async def test_no_part_of_a_purged_item_is_left(world: PurgeWorld) -> None:
    await filled(world, large=large(CANARY), kept=large("other"))
    record, other = await record_of(world, ITEM), await record_of(world, KEPT)
    mine = await parts(world, record.extraction_id)
    theirs = await parts(world, other.extraction_id)
    assert len(mine) > 5
    assert len(theirs) > 5
    assert marked(world) > len(mine) - 1
    await delete(world, ITEM)
    await world.expire()
    await world.clean()
    assert marked(world) == 0
    assert await parts(world, record.extraction_id) == []
    assert held(world, mine) == []
    assert await parts(world, other.extraction_id) == theirs
    assert held(world, theirs) == theirs
    assert await text_of(world, other) is not None


async def test_an_item_with_the_same_bytes_keeps_its_set(world: PurgeWorld) -> None:
    await filled(world, large=large(CANARY), twin=large(CANARY))
    record = await record_of(world, ITEM)
    assert await record_of(world, TWIN) != record
    assert (await record_of(world, TWIN)).extraction_id == record.extraction_id
    mine = await parts(world)
    await delete(world, ITEM)
    await world.expire()
    await world.clean()
    assert await parts(world) == mine
    assert held(world, mine) == mine
    assert await text_of(world, await record_of(world, TWIN)) is not None


async def test_a_set_in_use_is_never_touched(world: PurgeWorld) -> None:
    await filled(world, kept=large(CANARY))
    mine = await parts(world)
    await world.rows("UPDATE content_objects SET stored_at = now() - interval '900 days'")
    assert (await world.clean()).totals["blobs"] == 0
    assert held(world, mine) == mine


async def test_parts_made_shortly_before_the_purge_go_a_day_later(world: PurgeWorld) -> None:
    await filled(world, large=large(CANARY))
    record = await record_of(world, ITEM)
    mine = await parts(world)
    await delete(world, ITEM)
    await world.expire()
    # The result is old; its parts were made an hour ago.
    await world.rows(
        "UPDATE content_objects SET stored_at = now() - interval '1 hour' "
        "WHERE content_hash = ANY(%s)",
        mine,
    )
    await world.clean()
    assert await parts(world) == []
    assert await text_of(world, record) is None
    assert held(world, [str(record.result_hash)]) == []
    assert held(world, mine) == mine
    await world.rows("UPDATE content_objects SET stored_at = now() - interval '25 hours'")
    await world.clean()
    assert held(world, mine) == []
    assert marked(world) == 0


async def test_a_run_of_the_job_cut_short_leaves_nothing_for_good(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def cut_short(*_: object) -> bool:
        raise ConnectionError("cut short")

    monkeypatch.setattr(parts_store, "write", cut_short)
    with pytest.raises(ConnectionError):
        await filled(world, large=large(CANARY))
    assert await parts(world) == []
    assert marked(world) > 5  # the blobs of the parts, without rows
    await delete(world, ITEM)
    await world.expire()
    await world.clean()
    assert marked(world) == 0


async def test_the_parts_of_a_replaced_format_go(world: PurgeWorld) -> None:
    await filled(world, large=large("in use"))
    record = await record_of(world, ITEM)
    old = []
    for position in range(3):
        blob = await world.env.store.put(f"{CANARY} {position}".encode(), "text/plain")
        old.append(blob.content_hash)
    await world.rows("DELETE FROM extraction_parts")
    for position, part_hash in enumerate(old):
        await world.rows(
            "INSERT INTO extraction_parts VALUES (%s, 'text', %s, 2, %s)",
            record.extraction_id,
            position,
            part_hash,
        )
    await world.work("extract")
    new = await parts(world)
    assert not set(old) & set(new)
    await world.expire()
    await world.clean()
    assert held(world, old) == []
    assert held(world, new) == new
