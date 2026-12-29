"""Support for the tests of M12-100 (``docs/work/M12-100.md``). SYNTHETIC FIXTURES.

Three kinds of the rig's scripted fake: with ``still_gives`` (:class:`Calling`), without it
(:class:`Callless`) and with ``permissions_of`` too (:class:`Grouping`). ``OLD`` is the text of
before, ``SECRET`` in it; ``CLEAN`` is what the source holds when it opens the item.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from brain.core.connector_api import FetchedItem, ItemRef, Source
from tests.core.engine_support import HookedConnector, Rig
from tests.core.group_support import Grouped

SECRET = b"the text with the SECRET in it"
CLEAN = b"the clean text"


class Labelled(HookedConnector):
    """A title and a link of its own for an item, which change without the revision."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.titles: dict[str, str] = {}
        self.links: dict[str, str] = {}

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        item = await super().fetch(source, item_ref)
        name = item_ref.external_id
        return dataclasses.replace(
            item,
            title=self.titles.get(name, item.title),
            canonical_url=self.links.get(name, item.canonical_url),
        )


class Calling(Labelled):
    """With ``still_gives``: the refs of each call are kept, and it can fail or give nothing."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.asked: list[list[str]] = []
        self.fail_gives: Exception | None = None
        self.refuse = False

    async def still_gives(self, source: Source, refs: tuple[ItemRef, ...]) -> frozenset[str]:
        self.asked.append([ref.external_id for ref in refs])
        await self._hook("gives")
        if self.fail_gives is not None:
            raise self.fail_gives
        if self.refuse:
            return frozenset()
        return await super().still_gives(source, refs)


class Callless(Labelled):
    @property
    def still_gives(self) -> Any:
        raise AttributeError("no such call")


class Grouping(Calling, Grouped):
    pass


KINDS = [Calling, Callless, Grouping]


def groups_of(rig: Rig, *names: str) -> list[str]:
    return [rig.principal(name) for name in names]


def open_to(rig: Rig, ext: str, *names: str) -> None:
    rig.backend.set_permissions(ext, groups_of(rig, *names))


async def text_of(rig: Rig, ext: str) -> bytes:
    """The content of the item's current revision."""
    found = await rig.one(
        "SELECT r.content_hash FROM assets a JOIN asset_revisions r "
        "ON r.id = a.current_revision_id WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        ext,
    )
    return await rig.store.get(found)
