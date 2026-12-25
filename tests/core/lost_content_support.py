"""Items whose stored content is lost, on the rig of ``retired_support`` (``docs/work/M12-93.md``):
real PostgreSQL, the fake connector and store, the real extract job. Synthetic data only."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from brain.core.content_store import object_key
from brain.extraction import extract_job
from brain.extraction.extractor import Extractors
from brain.extraction.text_extractors import TextExtractor
from tests.core.retired_support import HoldRig
from tests.extraction.job_support import job


async def extract(hold: HoldRig) -> None:
    """The real extract job of the source, with the real adapter for plain text."""
    handler = extract_job.build_handler(hold.rig.env, Extractors((TextExtractor(),)))
    await handler(job(hold.rig.source_id))


async def content_hash(hold: HoldRig, item: str) -> str:
    found = await hold.rig.one(
        "SELECT r.content_hash FROM assets a JOIN asset_revisions r "
        "ON r.id = a.current_revision_id WHERE a.source_id = %s AND a.external_id = %s",
        hold.rig.source_id,
        item,
    )
    return str(found)


async def there(hold: HoldRig, item: str) -> bool:
    """Whether the store has the object of the item's content."""
    return await hold.rig.store.exists(await content_hash(hold, item))


async def lose_the_object(hold: HoldRig, item: str) -> None:
    await hold.rig.store._remove(object_key(await content_hash(hold, item)))


async def stalled(hold: HoldRig, item: str) -> str | None:
    """The reason of the stall of the item's current revision."""
    found = await hold.rig.rows(
        "SELECT t.reason FROM extraction_stalls t JOIN assets a "
        "ON a.current_revision_id = t.revision_id WHERE a.source_id = %s AND a.external_id = %s",
        hold.rig.source_id,
        item,
    )
    return str(found[0][0]) if found else None


async def by_a_stall(hold: HoldRig, *items: str) -> None:
    """The objects are gone before the items were extracted, and the extract job has met that."""
    for item in items:
        await lose_the_object(hold, item)
    await extract(hold)
    assert [await stalled(hold, item) for item in items] == ["blob_missing"] * len(items)


async def by_the_ledger(hold: HoldRig, *items: str) -> None:
    """The items were extracted, their objects are gone, and the bucket check deleted the rows."""
    await extract(hold)
    for item in items:
        await lose_the_object(hold, item)
        await hold.rig.rows(
            "DELETE FROM content_objects WHERE content_hash = %s", await content_hash(hold, item)
        )
        assert await stalled(hold, item) is None


Loss = Callable[..., Awaitable[None]]
LOSSES: dict[str, Loss] = {"stall": by_a_stall, "ledger": by_the_ledger}
