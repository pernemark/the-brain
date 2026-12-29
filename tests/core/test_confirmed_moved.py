"""What makes two reads of a content the same (``docs/work/M12-100.md`` decisions 1, 2 and 5):
the path with the revision, and the second read of the permissions with the second content.

SYNTHETIC FIXTURES. Every scene for a connector with ``still_gives``, one without it and one with
``permissions_of``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator

import pytest

from brain.core.connector_api import FetchedItem, ItemRef, Source
from tests.core.confirm_support import CLEAN, KINDS, SECRET, Callless, open_to, text_of
from tests.core.engine_support import Rig, make_rig

pytestmark = pytest.mark.anyio
OLD_PATH, NEW_PATH = "docs/a.md", "docs/renamed.md"


@pytest.fixture(params=KINDS, ids=lambda kind: kind.__name__.lower())
async def rig(request: pytest.FixtureRequest, engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=request.param) as made:
        yield made


@pytest.mark.parametrize(
    ("handler", "edited"),
    [("sync", True), ("reconcile", True), ("reconcile", False)],
    ids=["sync-edited", "reconcile-edited", "reconcile-at rest"],
)
async def test_renamed_between_content_and_permissions(
    rig: Rig, handler: str, edited: bool
) -> None:
    """A new reader never gets the item under the path of before the rename. Mutation: the path
    not compared."""
    rig.add("a", SECRET, "g", path=OLD_PATH)
    await rig.sync()
    if edited:
        rig.backend.change("a", b"edited")

    async def move(external_id: str) -> None:
        rig.connector.hooks.clear()
        rig.backend.rename(external_id, NEW_PATH)
        open_to(rig, external_id, "g", "h")

    rig.connector.hooks["permissions"] = move
    await (rig.sync() if handler == "sync" else rig.reconcile())
    assert await rig.sees("a", "g")
    if await rig.sees("a", "h"):
        assert (await rig.asset("a"))[1] == NEW_PATH
    await rig.sync()
    await rig.reconcile()
    assert await rig.sees("a", "h")
    assert (await rig.asset("a"))[1] == NEW_PATH


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_narrowed_and_edited_between_the_two_reads(rig: Rig, handler: str) -> None:
    """The second content is recorded with the second read, not with the first. Mutation: the
    first of the two reads used."""
    rig.add("a", b"first", "g", "h")
    await rig.sync()
    rig.backend.change("a", b"second")

    async def take_away(external_id: str) -> None:
        rig.connector.hooks.clear()
        rig.backend.change(external_id, SECRET)
        open_to(rig, external_id, "g")

    rig.connector.hooks["permissions_read"] = take_away
    await (rig.sync() if handler == "sync" else rig.reconcile())
    assert await text_of(rig, "a") == SECRET
    assert await rig.sees("a", "g")
    assert not await rig.sees("a", "h")


async def test_the_same_revision_over_another_text(engine_url: str) -> None:
    """Without the call the hash is compared too: a source whose revision stayed while the text
    changed gives nobody new the text that is held. Mutation: the hash not compared."""
    async with make_rig(engine_url, connector_cls=Callless) as rig:
        rig.add("a", SECRET, "g")
        await rig.sync()
        held, _ = await rig.current_revision("a")
        original = rig.connector.fetch

        async def same_revision(source: Source, ref: ItemRef) -> FetchedItem:
            item = await original(source, ref)
            return dataclasses.replace(item, source_revision=held)

        async def rewrite(external_id: str) -> None:
            rig.connector.hooks.clear()
            rig.backend.change(external_id, CLEAN)
            open_to(rig, external_id, "g", "h")
            rig.connector.fetch = same_revision  # type: ignore[method-assign, assignment]

        rig.connector.hooks["permissions"] = rewrite
        await rig.reconcile()
        assert await rig.sees("a", "g")
        if await rig.sees("a", "h"):
            assert await text_of(rig, "a") == CLEAN
