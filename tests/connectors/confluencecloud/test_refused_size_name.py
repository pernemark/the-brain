"""The name beside a refused size (``docs/work/M12-117.md`` criterion 5): a page, a blog post and an
attachment, with what this call read and nothing of the ref. Synthetic data only."""

from __future__ import annotations

from typing import Any

import pytest

from brain.core.connector_api import FetchedItem, ItemRef, ItemTooLarge, SeenItem

from .server import Cloud, checked, small_model, source

pytestmark = pytest.mark.anyio

OVER_THE_BOUND = 17 * 1024 * 1024  # the transport's bound for one answer is 16 MiB


def ref(ident: str) -> ItemRef:
    return ItemRef(ident, "ENG/an older path", "revision-of-before")


async def read(ident: str) -> tuple[FetchedItem, int]:
    cloud = Cloud(small_model())
    item = await checked().fetch(source(cloud), ref(ident))
    return item, len(cloud.sent)


async def refused(cloud: Cloud, ident: str, limit: int) -> tuple[SeenItem | None, int]:
    with pytest.raises(ItemTooLarge) as info:
        await checked().fetch(source(cloud, limit=limit), ref(ident))
    return info.value.seen, len(cloud.sent)


def name_of(item: FetchedItem) -> SeenItem:
    return SeenItem(
        item.ref.external_id, item.path, item.source_revision, item.title, item.canonical_url
    )


@pytest.mark.parametrize("ident", ["10", "blog20", "att30"])
async def test_the_name_is_the_one_read_in_this_call(ident: str) -> None:
    item, requests = await read(ident)
    seen, asked = await refused(Cloud(small_model()), ident, limit=3)
    assert seen == name_of(item)
    assert item.source_revision != ref(ident).source_revision
    assert asked <= requests  # an attachment's size is in its metadata: no download


async def test_a_metadata_size_that_understates_the_file() -> None:
    cloud = Cloud(small_model())
    cloud.tamper = lambda p, q, b: {**b, "fileSize": 1} if "/attachments/" in p else b
    item, requests = await read("att30")
    seen, asked = await refused(cloud, "att30", limit=3)
    assert seen == name_of(item)
    assert asked == requests


@pytest.mark.parametrize("ident", ["10", "att30"])
async def test_metadata_over_the_transports_bound_names_nothing(ident: str) -> None:
    def padded(path: str, query: Any, body: Any) -> Any:
        own = path.endswith(("/pages/10", "/attachments/att30"))
        return {**body, "padding": "x" * OVER_THE_BOUND} if own else body

    cloud = Cloud(small_model())
    cloud.tamper = padded
    assert (await refused(cloud, ident, limit=3))[0] is None
