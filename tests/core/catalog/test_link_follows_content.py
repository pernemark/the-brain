"""What ``revisions.record`` writes of a link (``docs/work/M12-106.md`` criterion 4, decision 5).

Real PostgreSQL, through ``assets.apply_change``. Synthetic data only.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core.catalog import assets
from brain.core.catalog.assets import Change
from brain.core.catalog.errors import RevisionConflict
from brain.core.catalog.revisions import RevisionInput
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import past, sha

pytestmark = pytest.mark.anyio

WAS = "https://example.invalid/was"
NOW = "https://example.invalid/now"
CAPTURED = past()


def seen(
    status: str = "fetched",
    link: str | None = NOW,
    history: str | None = "h2",
    content: str = "r1",
) -> RevisionInput:
    fetched = status == "fetched"
    return RevisionInput(
        "r1",
        status,
        content_hash=sha(content) if fetched else None,
        media_type="text/plain" if fetched else None,
        canonical_url=link,
        link_history=history,
        fetched_at=past(1) if fetched else None,
        reason=None if fetched else "ItemTooLarge",
    )


async def row(aconn: AConn, asset: UUID) -> tuple[Any, ...]:
    cursor = await aconn.execute(
        "SELECT canonical_url, link_history, crawl_status, reason, content_hash, media_type, "
        "owner, fetched_at, evidence_id, xmin::text FROM asset_revisions WHERE asset_id = %s",
        (asset,),
    )
    (found,) = await cursor.fetchall()
    return tuple(found)


async def recorded(
    aconn: AConn, source_id: UUID, revision: RevisionInput, key: str, **kw: Any
) -> UUID:
    change = Change(
        source_id=source_id,
        external_id="doc-1",
        kind="added",
        change_key=key,
        path="docs/a.md",
        revision=revision,
        **kw,
    )
    result = await assets.apply_change(aconn, change)
    assert result.asset_id is not None
    return result.asset_id


async def first(aconn: AConn, source_id: UUID) -> UUID:
    revision = RevisionInput(
        "r1",
        content_hash=sha("r1"),
        media_type="text/plain",
        canonical_url=WAS,
        link_history="h1",
        fetched_at=CAPTURED,
    )
    return await recorded(aconn, source_id, revision, "c1")


async def test_the_same_content_again_takes_the_link_and_its_history_and_nothing_else(
    aconn: AConn, source_id: UUID
) -> None:
    """Red on: decision 5 is left out."""
    asset = await first(aconn, source_id)
    before = await row(aconn, asset)
    await recorded(aconn, source_id, seen(), str(uuid4()))
    after = await row(aconn, asset)
    assert after[:2] == (NOW, "h2")
    assert after[2:9] == before[2:9]


async def test_a_history_alone_is_written(aconn: AConn, source_id: UUID) -> None:
    asset = await first(aconn, source_id)
    await recorded(aconn, source_id, seen(link=WAS), str(uuid4()))
    assert (await row(aconn, asset))[:2] == (WAS, "h2")


@pytest.mark.parametrize(
    "revision",
    [
        seen(status="failed"),
        seen(status="denied"),
        seen(status="skipped"),
        seen(link=None),
        seen(link=WAS, history="h1"),
    ],
    ids=["failed", "denied", "skipped", "no link", "nothing differs"],
)
async def test_what_leaves_the_row_of_a_fetched_revision_as_it_is(
    aconn: AConn, source_id: UUID, revision: RevisionInput
) -> None:
    """Red on: decision 5 is done for an observation without a link or not fetched."""
    asset = await first(aconn, source_id)
    before = await row(aconn, asset)
    await recorded(aconn, source_id, revision, str(uuid4()))
    assert await row(aconn, asset) == before


async def test_a_replayed_key_writes_no_link(aconn: AConn, source_id: UUID) -> None:
    asset = await first(aconn, source_id)
    before = await row(aconn, asset)
    await recorded(aconn, source_id, seen(), "c1")
    assert await row(aconn, asset) == before


async def test_another_hash_is_a_conflict_and_keeps_the_link(aconn: AConn, source_id: UUID) -> None:
    asset = await first(aconn, source_id)
    before = await row(aconn, asset)
    with pytest.raises(RevisionConflict):
        await recorded(aconn, source_id, seen(content="other"), str(uuid4()))
    assert await row(aconn, asset) == before


async def test_a_history_without_a_link_is_not_stored(aconn: AConn, source_id: UUID) -> None:
    asset = await recorded(aconn, source_id, seen(link=None), "c1")
    assert (await row(aconn, asset))[:2] == (None, None)
