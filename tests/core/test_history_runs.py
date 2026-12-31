"""Two runs at once, and a batch that names no history (``docs/work/M12-106.md`` criteria 12 and
16). Real PostgreSQL through the real handlers, barriers between the runs. Synthetic data only.

In every case no older revision gives a commit of a history that was left.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from brain.core.connector_api import RateLimited
from tests.core.engine_support import Pause, Rig, make_rig, reconcile_between
from tests.core.history_support import (
    asked,
    cited,
    edit,
    hold,
    name,
    pinned,
    revision,
    stored,
)
from tests.core.listed_link_support import lists_links
from tests.mcp.older_support import BEFORE, extract, readers

pytestmark = pytest.mark.anyio


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url) as made:
        lists_links(made)
        yield made


async def first(rig: Rig, ext: str = "a") -> str:
    """``ext`` held under ``h1`` and listed whole; the revision that becomes an older one."""
    hold(rig, ext, "h1", "c1")
    await rig.sync()
    await rig.reconcile()
    await extract(rig)
    return await revision(rig, ext, "c1")


async def link(rig: Rig, older: str, ext: str = "a") -> str:
    group = [rig.principal("g")]
    async with readers(rig, group, group) as seen:
        return str((await cited(seen, ext, older, BEFORE))["link"])


async def waits_for_a_lock(rig: Rig) -> None:
    async with asyncio.timeout(20):
        while not await rig.rows("SELECT 1 FROM pg_locks WHERE NOT granted"):  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def test_a_sync_that_read_the_former_history_beside_a_reconcile_of_the_new_one(
    rig: Rig,
) -> None:
    """The sync holds the checkpoint lock from its batch on, so the reconcile writes after it."""
    older = await first(rig)
    edit(rig, "a", "c2")
    pause = Pause()
    rig.connector.hooks["fetch"] = pause
    sync = asyncio.create_task(rig.sync())
    await asyncio.wait_for(pause.reached.wait(), 20)
    del rig.connector.hooks["fetch"]
    name(rig, "h2")
    reconcile = asyncio.create_task(rig.reconcile())
    await waits_for_a_lock(rig)
    pause.release()
    await asyncio.wait_for(asyncio.gather(sync, reconcile), 30)
    assert await stored(rig) == ("h2", "h2")
    assert await link(rig, older) == pinned("c2", "a")


@pytest.mark.parametrize("at", ["discovered", "permissions"])
async def test_a_reconcile_listed_before_the_rewrite_never_puts_the_former_name_back(
    rig: Rig, at: str
) -> None:
    """The sync commits the new name after ``discover``: before the reconcile writes the
    collections, and after. Red on: the reconcile stores its name without the comparison, or
    compares with a name read after ``discover``; the collection's stored name is put with a link
    in place of the run's."""
    older = await first(rig)
    hold(rig, "c", "h1", "c1")  # no sync brings it: the reconcile fetches it

    async def rewritten() -> None:
        name(rig, "h2")
        rig.backend.events.pop()  # the sync sees only the new name, not the new item
        await rig.sync()

    await reconcile_between(rig, at, rewritten)
    assert await stored(rig) == ("h2", "h1")
    assert len(await asked(rig)) == 1
    edit(rig, "a", "c2")
    edit(rig, "c", "c2")
    await rig.sync()
    assert await link(rig, older) == pinned("c2", "a")
    await extract(rig)
    assert await link(rig, await revision_without_name(rig, "c"), "c") == pinned("c2", "c")


async def revision_without_name(rig: Rig, ext: str) -> str:
    """The revision of ``ext`` that is not current."""
    ((found,),) = await rig.rows(
        "SELECT r.source_revision FROM asset_revisions r JOIN assets a ON a.id = r.asset_id "
        "WHERE a.source_id = %s AND a.external_id = %s AND r.id <> a.current_revision_id",
        rig.source_id,
        ext,
    )
    return str(found)


async def test_a_link_written_under_the_former_name_after_a_sync_stored_the_new_one_is_closed(
    rig: Rig,
) -> None:
    """The reconcile fetched ``c`` under ``h1`` and writes it after the sync stored ``h2``."""
    await first(rig)
    hold(rig, "c", "h1", "c1")
    rig.backend.events.pop()

    async def rewritten() -> None:
        name(rig, "h2")
        await rig.sync()

    await reconcile_between(rig, "fetch", rewritten)
    ((kept,),) = await rig.rows(
        "SELECT r.link_history FROM asset_revisions r JOIN assets a ON a.id = r.asset_id "
        "WHERE a.external_id = 'c'"
    )
    assert kept == "h1"


async def test_a_batch_that_fails_has_stored_its_names_before_its_items(rig: Rig) -> None:
    """What such a batch commits of its items is committed beside the new name, so no older
    revision is left open. Red on: the name is stored after the items."""
    hold(rig, "a", "h1", "c1")
    await rig.sync()
    await extract(rig)
    older = await revision(rig, "a", "c1")
    edit(rig, "a", "c2")
    await rig.sync()
    name(rig, "h2")
    hold(rig, "c", "h2", "c1")
    rig.connector.fail_fetch["c"] = RateLimited()
    with pytest.raises(RateLimited):
        await rig.sync()
    assert await stored(rig) == ("h2", "h1")
    assert await link(rig, older) == pinned("c2", "a")


# --- criterion 16: a batch that goes on from a checkpoint and names none --------------------------


async def test_the_links_of_a_batch_without_a_history_are_closed_later(rig: Rig) -> None:
    hold(rig, "a", "h1", "c1")
    await rig.sync()
    name(rig, None)
    edit(rig, "a", "c2")
    await rig.sync()  # from a checkpoint, names nothing: stored without a name
    assert await stored(rig) == ("h1", "h1")
    await extract(rig)
    middle = await revision(rig, "a", "c2")
    edit(rig, "a", "c3")
    await rig.sync()
    assert await link(rig, middle) == pinned("c3", "a")
