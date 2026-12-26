"""When the content store is asked no more (``docs/work/M12-95.md`` decision 1). No I/O."""

from __future__ import annotations

import gc
import logging
import weakref
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from brain.core.connector_api import (
    ConnectorError,
    FetchedItem,
    ItemDenied,
    ItemRef,
    PermissionEvidence,
    RateLimited,
    Source,
)
from brain.core.content_store import (
    BlobRef,
    ContentIntegrityError,
    ContentStoreError,
    ContentStoreUnavailable,
    blob_ref,
)
from brain.core.item_reads import FETCHED, FetchMeter
from brain.core.store_refusals import Refusals
from brain.testing.fake_connector import make_source

pytestmark = pytest.mark.anyio

SOURCE = make_source()
REF = ItemRef("an-item", "docs/a.txt", "r1")


class OneItem:
    """A source and a store in one: ``fetch`` raises ``source`` and ``put`` raises ``store``."""

    def __init__(self) -> None:
        self.source: Exception | None = None
        self.store: BaseException | None = None
        self.fetched = 0

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        self.fetched += 1
        if self.source is not None:
            raise self.source
        now = datetime.now(UTC)
        return FetchedItem(
            REF, "r1", b"text", "text/plain", "a", "docs/a.txt", "https://example.invalid/a", None,
            now,
        )  # fmt: skip

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        raise AssertionError("not asked")

    async def put(self, data: bytes, media_type: str) -> BlobRef:
        if self.store is not None:
            raise self.store
        return blob_ref(data, media_type)


async def run(refusals: Refusals, acts: str) -> int:
    """One fetch for each letter: ``-`` is refused, ``+`` stored, ``e`` an error of the source,
    ``d`` denied. How many were fetched."""
    world: Any = OneItem()
    for act in acts:
        world.store = ContentStoreUnavailable() if act == "-" else None
        world.source = {"e": ConnectorError("no"), "d": ItemDenied("no")}.get(act)
        await refusals.fetch(world, SOURCE, REF, world, FetchMeter())
    return int(world.fetched)


@pytest.mark.parametrize(
    ("acts", "fetched"),
    [
        ("--+--+--", 8),
        ("---+", 3),
        ("+---+", 4),
        ("--e-+", 4),
        ("--d-+", 4),
        ("e--e-e", 5),
        ("eeee", 4),
        ("--+--+--+--+--+--", 14),
        ("-+" * 12, 19),
    ],
)
async def test_three_in_a_row_or_ten_in_all_stop_the_fetches(acts: str, fetched: int) -> None:
    """Mutations: a stored content does not start the count again, or an error of the source does;
    no count in all; no count at all."""
    refusals = Refusals()
    assert await run(refusals, acts) == fetched
    assert refusals.stopped is (fetched < len(acts))
    assert refusals.left == acts[:fetched].count("-") + len(acts) - fetched


async def test_what_was_not_stored_gives_nothing_and_the_rest_is_the_fetch() -> None:
    world: Any = OneItem()
    refusals = Refusals()
    found = await refusals.fetch(world, SOURCE, REF, world, FetchMeter())
    assert found is not None
    assert found.status == FETCHED
    world.store = ContentIntegrityError()
    meter = FetchMeter()
    assert await refusals.fetch(world, SOURCE, REF, world, meter) is None
    assert meter.fetched == 4
    assert type(refusals.error) is ContentIntegrityError


@pytest.mark.parametrize(
    "error", [psycopg.OperationalError(), OSError(), KeyboardInterrupt(), ValueError()]
)
async def test_only_an_error_of_the_store_is_a_refusal(error: BaseException) -> None:
    """Mutation: an error of the database taken for a refusal."""
    world: Any = OneItem()
    world.store = error
    refusals = Refusals()
    with pytest.raises(type(error)):
        await refusals.fetch(world, SOURCE, REF, world, FetchMeter())
    assert (refusals.error, refusals.left, refusals.in_all) == (None, 0, 0)


async def test_a_limit_of_the_source_is_raised() -> None:
    world: Any = OneItem()
    world.source = RateLimited(5)
    with pytest.raises(RateLimited):
        await Refusals().fetch(world, SOURCE, REF, world, FetchMeter())


async def test_the_kept_error_holds_neither_the_content_nor_what_the_client_said() -> None:
    class Held:
        """Something that the frame of a ``put`` holds."""

    kept: list[weakref.ref[Held]] = []

    class Store:
        async def put(self, data: bytes, media_type: str) -> BlobRef:
            held = Held()
            kept.append(weakref.ref(held))
            try:
                raise OSError("https://store.example.invalid/bucket")
            except OSError:
                raise ContentStoreUnavailable from None

    refusals = Refusals()
    assert await refusals.fetch(OneItem(), SOURCE, REF, Store(), FetchMeter()) is None  # type: ignore[arg-type]
    gc.collect()
    assert kept[0]() is None
    assert isinstance(refusals.error, ContentStoreError)
    assert (refusals.error.__context__, refusals.error.__cause__) == (None, None)


async def test_the_warning_is_one_and_names_only_the_source(
    caplog: pytest.LogCaptureFixture,
) -> None:
    source_id = uuid4()
    with caplog.at_level(logging.INFO, "brain.core"):
        Refusals().log(source_id)
        assert caplog.records == []
        refusals = Refusals()
        await run(refusals, "-----")
        refusals.log(source_id)
    [record] = caplog.records
    assert record.levelno == logging.WARNING
    assert vars(record)["fields"] == {
        "source_id": str(source_id),
        "count": 5,
        "error": "ContentStoreUnavailable",
    }
