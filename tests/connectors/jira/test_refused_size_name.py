"""The name beside a refused size (``docs/work/M12-117.md`` criterion 5): a project, an issue and a
comment (this connector has no attachment items), with what this call read and nothing of the ref.
Synthetic data only."""

from __future__ import annotations

import pytest

from brain.core.connector_api import FetchedItem, ItemRef, ItemTooLarge, SeenItem

from .server import FakeSite, comment, connector, issue, project, serve, source

pytestmark = pytest.mark.anyio

OVER_THE_BOUND = 17 * 1024 * 1024  # the transport's bound for one answer is 16 MiB
PATHS = {
    "project:10000": "ALPHA",
    "20000": "ALPHA/ALPHA-1",
    "comment:30000": "ALPHA/ALPHA-1/comment-30000",
}


def site(**fields: str) -> FakeSite:
    made = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[issue("20000", "ALPHA-1", "10000", **fields)],
    )
    made.comments["20000"] = [comment("30000")]
    return made


def ref(ident: str) -> ItemRef:
    return ItemRef(ident, PATHS[ident], "revision-of-before")


async def read(ident: str) -> tuple[FetchedItem, int]:
    transport = serve(site())
    item = await connector().fetch(source(transport, "ALPHA"), ref(ident))
    return item, len(transport.sent)


async def refused(made: FakeSite, ident: str, limit: int) -> tuple[SeenItem | None, int]:
    transport = serve(made)
    with pytest.raises(ItemTooLarge) as info:
        await connector().fetch(source(transport, "ALPHA", limit=limit), ref(ident))
    return info.value.seen, len(transport.sent)


@pytest.mark.parametrize("ident", PATHS)
async def test_the_name_is_the_one_read_in_this_call(ident: str) -> None:
    item, requests = await read(ident)
    seen, asked = await refused(site(), ident, limit=3)
    assert seen == SeenItem(ident, item.path, item.source_revision, item.title, item.canonical_url)
    assert item.source_revision != ref(ident).source_revision
    assert asked == requests


async def test_metadata_over_the_transports_bound_names_nothing() -> None:
    made = site(description="x" * OVER_THE_BOUND)
    assert (await refused(made, "20000", limit=3))[0] is None
