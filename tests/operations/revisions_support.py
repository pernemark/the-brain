"""A world with earlier revisions of one item (M12-111): the purge's world, real stores.

SYNTHETIC FIXTURES. ``OLD`` marks the text of the earlier revision ``beta`` alone, so that what is
left of it can be searched for in every store.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import revisions as catalog_revisions
from brain.core.catalog.revisions import RevisionInput
from brain.operations import revisions_calc as calc
from brain.operations import revisions_run as run
from brain.testing.fake_connector import revision_of
from tests.core.retired_support import HOLD_SRC
from tests.operations.purge_support import PurgeWorld

OLD = "OLD-BETA-TEXT"
ITEM, SIBLING = "changing", "sibling"
TARGET = "[a link](https://docs.example.org/docs/sibling.md)"
ALPHA = "# Heading\n\nThe alpha text, which another item holds too.\n"
BETA = f"# Heading {OLD}\n\nThe {OLD} body.\n\n{TARGET}\n"
GAMMA = "# Heading\n\nThe gamma text, which is current.\n"
RETAG = "retagged"


def sha(text: str) -> str:
    return revision_of(text.encode()).removeprefix("sha256-")


@dataclass
class History:
    """``alpha`` (its bytes are the sibling's too), ``beta``, ``retag`` (the bytes of ``beta``
    under another source revision) and the current ``gamma``."""

    world: PurgeWorld
    asset: UUID
    ids: dict[str, UUID]

    @property
    def earlier(self) -> list[UUID]:
        return [self.ids["alpha"], self.ids["beta"], self.ids["retag"]]

    async def count(self) -> calc.Count:
        return await run.count(self.world.settings, HOLD_SRC, ITEM)

    async def digest(self) -> str:
        return str((await self.count()).report()["digest"])

    async def remove(self, *names: str, expected: str | None = None) -> run.Removal:
        """The named revisions, or with none all earlier ones."""
        named = [self.ids[name] for name in names] or None
        given = expected or await self.digest()
        return await run.remove(self.world.settings, HOLD_SRC, ITEM, named, given)

    async def row(self, name: str) -> tuple[Any, ...]:
        (row,) = await self.world.rows(
            "SELECT crawl_status, content_hash, media_type, owner, canonical_url, reason "
            "FROM asset_revisions WHERE id = %s",
            self.ids[name],
        )
        return row

    async def observe(self, source_revision: str, status: str, text: str | None = None) -> None:
        """What the catalog does when the source shows this revision of the item."""
        found = RevisionInput(
            source_revision,
            content_hash=None if text is None else sha(text),
            media_type=None if text is None else "text/markdown",
            crawl_status=status,
            reason=None if status == "fetched" else "synthetic",
        )
        async with await psycopg.AsyncConnection.connect(self.world.url) as conn:
            await catalog_revisions.record(conn, self.asset, found)

    def blobs(self) -> set[str]:
        return {key.rsplit("/", 1)[-1] for key in self.world.objects()}

    async def held(self, text: str) -> bool:
        """Whether the bytes of ``text`` are in the store."""
        return any(data == text.encode() for data in self.world.objects().values())

    async def accounted(self) -> None:
        """No stored bytes that a count does not show, and none gone that a fetched row names."""
        listed = await self.world.rows("SELECT content_hash FROM content_objects")
        stored = {hashed for (hashed,) in listed}
        fetched = await self.world.rows(
            "SELECT content_hash FROM asset_revisions WHERE crawl_status = 'fetched'"
        )
        assert {hashed for (hashed,) in fetched} <= stored
        for text in (ALPHA, BETA, GAMMA):
            assert await self.held(text) == (sha(text) in stored)
        if await self.held(BETA):
            named = await self.world.rows(
                "SELECT 1 FROM asset_revisions WHERE content_hash = %s", sha(BETA)
            )
            assert named, "the bytes are there and no revision shows them"


async def history(world: PurgeWorld, *, aged: bool = True) -> History:
    world.put(ITEM, ALPHA)
    world.put(SIBLING, ALPHA)
    await world.settle()
    for text in (BETA, GAMMA):
        world.put(ITEM, text)
        await world.settle()
    asset = await world.id_of(ITEM)
    rows = await world.rows(
        "SELECT id, content_hash FROM asset_revisions WHERE asset_id = %s", asset
    )
    by_hash = {hashed: UUID(str(found)) for found, hashed in rows}
    ids = {name: by_hash[sha(text)] for name, text in _texts()}
    made = History(world, asset, ids)
    await made.observe(RETAG, "fetched", BETA)
    ((retag,),) = await world.rows(
        "SELECT id FROM asset_revisions WHERE source_revision = %s", RETAG
    )
    ids["retag"] = UUID(str(retag))
    if aged:
        await world.expire()
    return made


def _texts() -> tuple[tuple[str, str], ...]:
    return ("alpha", ALPHA), ("beta", BETA), ("gamma", GAMMA)
