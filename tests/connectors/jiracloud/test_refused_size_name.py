"""The name beside a refused size (``docs/work/M12-117.md`` criterion 5): an issue and a comment,
with what this call read and nothing of the ref. Synthetic data only."""

from __future__ import annotations

import pytest

from brain.core.connector_api import FetchedItem, ItemRef, ItemTooLarge, SeenItem

from .site import Comment, Site, config, connector, small_site, source, transport

pytestmark = pytest.mark.anyio

OVER_THE_BOUND = 17 * 1024 * 1024  # the transport's bound for one answer is 16 MiB
PATHS = {"20001": "ALPHA/ALPHA-9", "comment:30001": "ALPHA/ALPHA-1/comment-30001"}


def site() -> Site:
    made = small_site()
    made.issues["20001"].comments["30001"] = Comment()
    return made


def ref(ident: str) -> ItemRef:
    return ItemRef(ident, PATHS[ident], "revision-of-before")


async def read(ident: str) -> tuple[FetchedItem, int]:
    wire = transport(site())
    item = await connector().fetch(source(wire, config("ALPHA")), ref(ident))
    return item, len(wire.sent)


async def refused(made: Site, ident: str, limit: int) -> tuple[SeenItem | None, int]:
    wire = transport(made)
    with pytest.raises(ItemTooLarge) as info:
        await connector().fetch(source(wire, config("ALPHA"), limit=limit), ref(ident))
    return info.value.seen, len(wire.sent)


@pytest.mark.parametrize("ident", PATHS)
async def test_the_name_is_the_one_read_in_this_call(ident: str) -> None:
    item, requests = await read(ident)
    seen, asked = await refused(site(), ident, limit=3)
    assert seen == SeenItem(ident, item.path, item.source_revision, item.title, item.canonical_url)
    assert item.source_revision != ref(ident).source_revision
    assert asked == requests


async def test_metadata_over_the_transports_bound_names_nothing() -> None:
    made = site()
    made.issues["20001"].description = "x" * OVER_THE_BOUND
    assert (await refused(made, "20001", limit=3))[0] is None
