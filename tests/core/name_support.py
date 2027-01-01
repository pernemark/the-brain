"""Support for the tests of M12-118 (``docs/work/M12-118.md``). SYNTHETIC FIXTURES.

The three shapes of connector of ``confirm_support``, whose items can be over the size limit: their
``fetch`` then raises ``ItemTooLarge`` with the name the source has for them now.
"""

from __future__ import annotations

from typing import Any

from brain.core.catalog import assets
from brain.core.connector_api import FetchedItem, ItemRef, ItemTooLarge, SeenItem, Source
from tests.core.confirm_support import Calling, Callless, Grouping, Labelled
from tests.core.engine_support import Rig
from tests.core.levels_support import principals

OLD_PATH, NEW_PATH = "docs/old.txt", "docs/new.txt"
OLD_TITLE, NEW_TITLE = "Old title", "New title"
OLD_LINK, NEW_LINK = "https://example.invalid/old", "https://example.invalid/new"


class Large(Labelled):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.big: set[str] = set()

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        ext = item_ref.external_id
        item = self.backend.items.get(ext)
        if ext not in self.big or item is None or item.deleted:
            return await super().fetch(source, item_ref)
        self.fetched.append(ext)
        await self._hook("fetch", ext)
        if ext in self.fail_fetch:
            raise self.fail_fetch[ext]
        title = self.titles.get(ext, item.title or item.path.rsplit("/", 1)[-1])
        seen = SeenItem(ext, item.path, item.revision, title, self.backend.link_of(ext))
        raise ItemTooLarge("synthetic", seen=seen)


class LargeCalling(Calling, Large):
    pass


class LargeCallless(Callless, Large):
    pass


class LargeGrouping(Grouping, Large):
    pass


SHAPES = [LargeCalling, LargeCallless, LargeGrouping]


def textless(rig: Rig, ext: str, why: str) -> None:
    """``ext`` has no content to be had from here on, ``why``: large, failed or skipped."""
    if why == "large":
        assert isinstance(rig.connector, Large)
        rig.connector.big.add(ext)
    elif why == "failed":
        rig.backend.failing.add(ext)
    else:
        rig.backend.skipped[ext] = "synthetic"


def open_item(rig: Rig, ext: str, *names: str) -> None:
    """``*`` is everybody."""
    rig.backend.set_permissions(ext, sorted(principals(rig, "".join(names))))


def named(rig: Rig, ext: str, *groups: str) -> None:
    """A new item with the old path, title and link."""
    rig.add(ext, b"one", *groups, path=OLD_PATH)
    rig.backend.links[ext] = OLD_LINK
    rig.backend.retitle(ext, OLD_TITLE)


async def shown_name(rig: Rig, ext: str) -> tuple[str, str | None, str | None]:
    import psycopg

    async with await psycopg.AsyncConnection.connect(rig.url) as conn:
        asset = await assets.get(conn, rig.source_id, ext)
    assert asset is not None
    return asset.path, asset.title, asset.canonical_url
