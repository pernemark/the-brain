"""``brain.core.catalog.lost_content`` (``docs/work/M12-93.md`` decision 1): which items of a source
have lost their content. Real PostgreSQL, synthetic data.

Mutations, each red: one half of the rule left out; a stall with any reason taken; a stall older
than the last ``put`` taken, or one of the same time not; one of another revision taken; the item's
state, its revision's or its source not asked.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from brain.core.catalog import lost_content
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import sha
from tests.core.catalog.item_lock_support import an_item, rows

pytestmark = pytest.mark.anyio

OTHERS = ("service_unavailable", "result_not_reproduced")


async def kept(conn: AConn, content: str) -> None:
    await conn.execute(
        "INSERT INTO content_objects (content_hash, size, media_type) VALUES (%s, 1, 'text/plain')",
        (sha(content),),
    )


async def item(conn: AConn, source_id: UUID, content: str, stall: str | None = None) -> UUID:
    """A live item with the current revision ``r1`` of ``content``, stalled with ``stall``."""
    made = await an_item(conn, source_id)
    await conn.execute(
        "UPDATE asset_revisions SET content_hash = %s WHERE id = %s",
        (sha(content), made.revision_id),
    )
    if stall is not None:
        await conn.execute(
            "INSERT INTO extraction_stalls (revision_id, asset_id, selection, reason, extractor, "
            "attempts, first_at, last_at) VALUES (%s, %s, 's', %s, %s, 1, now(), now())",
            (
                made.revision_id,
                made.asset_id,
                stall,
                "fake" if stall == "service_unavailable" else None,
            ),
        )
    return made.asset_id


async def test_the_lost_items_of_a_source(aconn: AConn, source_id: UUID) -> None:
    here, gone = f"here {uuid4()}", f"gone {uuid4()}"
    await kept(aconn, here)
    lost = {
        "no row": await item(aconn, source_id, gone),
        "no row either": await item(aconn, source_id, gone),
        "missing": await item(aconn, source_id, here, "blob_missing"),
        "damaged": await item(aconn, source_id, here, "blob_damaged"),
        "both": await item(aconn, source_id, gone, "blob_missing"),
    }
    await item(aconn, source_id, here)
    for reason in OTHERS:
        await item(aconn, source_id, here, reason)
    assert await lost_content.of_source(aconn, source_id) == set(lost.values())


async def test_a_stall_of_an_older_revision_is_no_loss(aconn: AConn, source_id: UUID) -> None:
    older, newer = f"older {uuid4()}", f"newer {uuid4()}"
    for content in (older, newer):
        await kept(aconn, content)
    asset = await item(aconn, source_id, older, "blob_missing")
    await aconn.execute(
        "WITH made AS (INSERT INTO asset_revisions "
        "(asset_id, source_revision, content_hash, crawl_status) "
        "VALUES (%s, 'r2', %s, 'fetched') RETURNING id) "
        "UPDATE assets SET current_revision_id = made.id FROM made WHERE assets.id = %s",
        (asset, sha(newer), asset),
    )
    assert await lost_content.of_source(aconn, source_id) == set()


async def test_a_stall_counts_until_the_content_is_put_again(aconn: AConn, source_id: UUID) -> None:
    content = f"content {uuid4()}"
    await kept(aconn, content)
    lost = await item(aconn, source_id, content, "blob_missing")
    for age, counts in (("-1 microsecond", False), ("0", True), ("1 microsecond", True)):
        await aconn.execute(
            "UPDATE extraction_stalls t SET last_at = c.stored_at + %s::interval "
            "FROM content_objects c WHERE c.content_hash = %s AND t.asset_id = %s",
            (age, sha(content), lost),
        )
        assert await lost_content.of_source(aconn, source_id) == ({lost} if counts else set())


@pytest.mark.parametrize("how", ["no row", "stall"])
async def test_items_that_nothing_fetches_again(aconn: AConn, source_id: UUID, how: str) -> None:
    """One that was deleted, one whose newer revision was denied, and one of another source."""
    content = f"content {uuid4()}"
    stall = "blob_missing" if how == "stall" else None
    if stall is not None:
        await kept(aconn, content)
    lost = await item(aconn, source_id, content, stall)
    deleted = await item(aconn, source_id, content, stall)
    await aconn.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", (deleted,))
    denied = await item(aconn, source_id, content, stall)
    await aconn.execute(
        "WITH made AS (INSERT INTO asset_revisions (asset_id, source_revision, crawl_status, "
        "reason) VALUES (%s, 'r2', 'denied', 'denied') RETURNING id, asset_id) "
        "UPDATE assets SET current_revision_id = made.id FROM made WHERE assets.id = made.asset_id",
        (denied,),
    )
    ((other,),) = await rows(
        aconn,
        "INSERT INTO sources (name, connector_type) VALUES (%s, 'fake') RETURNING id",
        f"other-{uuid4()}",
    )
    elsewhere = await item(aconn, other, content, stall)
    assert await lost_content.of_source(aconn, source_id) == {lost}
    assert await lost_content.of_source(aconn, other) == {elsewhere}
