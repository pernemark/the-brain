"""The name beside a refused size (``docs/work/M12-117.md`` criterion 5): a page, a blog post and an
attachment, with what this call read and nothing of the ref. Synthetic data only."""

from __future__ import annotations

import dataclasses

import pytest

from brain.core.connector_api import FetchedItem, ItemRef, ItemTooLarge, SeenItem

from .server import FakeSite, Json, basic_site, connector, page, serve, source, space_body

pytestmark = pytest.mark.anyio

OVER_THE_BOUND = 17 * 1024 * 1024  # the transport's bound for one answer is 16 MiB


def ref(ident: str) -> ItemRef:
    return ItemRef(ident, "ALPHA/an older path", "revision-of-before")


async def read(site: FakeSite, ident: str) -> tuple[FetchedItem, int]:
    transport = serve(site)
    item = await connector().fetch(source(transport, "ALPHA"), ref(ident))
    return item, len(transport.sent)


async def refused(site: FakeSite, ident: str, limit: int) -> tuple[SeenItem | None, int]:
    transport = serve(site)
    with pytest.raises(ItemTooLarge) as info:
        await connector().fetch(source(transport, "ALPHA", limit=limit), ref(ident))
    return info.value.seen, len(transport.sent)


def name_of(item: FetchedItem) -> SeenItem:
    return SeenItem(
        item.ref.external_id, item.path, item.source_revision, item.title, item.canonical_url
    )


@pytest.mark.parametrize("ident", ["1001", "1003", "att2001"])
async def test_the_name_is_the_one_read_in_this_call(ident: str) -> None:
    item, requests = await read(basic_site(), ident)
    seen, asked = await refused(basic_site(), ident, limit=3)
    assert seen == name_of(item)
    assert (item.path, item.source_revision) != (ref(ident).path, ref(ident).source_revision)
    assert asked == requests  # this connector takes no size from the metadata: the same reads


@pytest.mark.parametrize("ident", ["1001", "att2001"])
async def test_metadata_over_the_transports_bound_names_nothing(ident: str) -> None:
    site = basic_site()
    body: Json = site.contents[0] if ident == "1001" else site.contents[3]
    body["padding"] = "x" * OVER_THE_BOUND
    assert (await refused(site, ident, limit=3))[0] is None


async def test_a_new_title_is_the_one_said() -> None:
    site = FakeSite(
        spaces={"ALPHA": space_body("ALPHA")},
        contents=[page("1001", "ALPHA", title="The new title")],
    )
    seen, _ = await refused(site, "1001", limit=3)
    assert seen is not None
    assert seen.title == "The new title"
    older = dataclasses.replace(ref("1001"), path="ALPHA/The old title")
    assert seen.path != older.path
