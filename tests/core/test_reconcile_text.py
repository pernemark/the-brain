"""A reconcile with connector text the one predicate refuses (``docs/work/M02-15.md`` 4 b, c, 5).

A listed item whose text is refused counts as listed (it is no missing-item deletion), is neither
fetched nor read, and goes to the failure record with ``error`` evidence; one whose external id is
refused writes nothing; a refused collection is not written and its items get no collection. The
run ends ``succeeded`` and its missing-item deletions still run. Real PostgreSQL, the fake
connector and store. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from brain.core import connector_text
from brain.core.connector_api import (
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    InvalidValue,
    ItemRef,
)
from tests.core.coverage_support import states
from tests.core.engine_support import Rig
from tests.core.text_support import (
    NUL,
    SURROGATE,
    Scripted,
    no_canary_in_any_row,
    over,
    scripted_rig,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def srig(engine_url: str) -> AsyncIterator[tuple[Rig, Scripted]]:
    async with scripted_rig(engine_url) as made:
        yield made


async def count(rig: Rig, table: str) -> int:
    return int(await rig.one(f"SELECT count(*) FROM {table}"))


def swapped[T](value: T, field: str, bad: object) -> T:
    try:
        return dataclasses.replace(value, **{field: bad})  # type: ignore[type-var]
    except InvalidValue:
        copy = dataclasses.replace(value)  # type: ignore[type-var]
        object.__setattr__(copy, field, bad)
        return copy


def editing(ext: str, edit: Callable[[DiscoveredItem], DiscoveredItem]) -> Any:
    def apply(found: Discovery) -> Discovery:
        items = [edit(i) if i.ref.external_id == ext else i for i in found.items]
        result = Discovery(found.collections, [])
        object.__setattr__(result, "items", tuple(items))
        return result

    return apply


async def test_a_listed_item_with_refused_text_is_hidden_and_a_missing_item_deleted(
    srig: tuple[Rig, Scripted],
) -> None:
    """Mutation (10): a refused item with a valid id treated as not listed is deleted.
    Mutation (11): no ``error`` evidence for it, and its grant g stays current."""
    rig, connector = srig
    for ext in ("a", "m", "b"):
        rig.add(ext, f"content {ext}".encode(), "g")
    await rig.sync()
    rig.backend.delete("m")  # only reconcile sees it: no event is read before it runs
    rig.backend.events.pop()

    def edit(found: Discovery) -> Discovery:
        items = []
        for item in found.items:
            if item.ref.external_id == "a":
                item = swapped(item, "reason", NUL)
                item = swapped(item, "status", "skipped")
            items.append(item)
        extra = DiscoveredItem(ItemRef(NUL, "docs/bad.txt", "r"), None, "available")
        result = Discovery(found.collections, [])
        object.__setattr__(result, "items", (*items, extra))
        return result

    connector.edit_discovery = edit
    reads_before = list(connector.permission_reads)
    await rig.reconcile()
    _, status, counts = (await rig.runs())[-1]
    assert status == "succeeded"
    assert (await rig.asset("m"))[2] is True  # the missing-item deletion ran (D13)
    assert (await rig.asset("a"))[2] is False  # listed: not deleted
    assert await rig.current_evidence("a") == ("error", [])
    assert not await rig.sees("a")
    assert (await states(rig))["a"] == ("failed", "contract_violation")
    assert [kind for kind, _ in await rig.changes("a")][-1] == "failed"
    assert "a" not in connector.permission_reads[len(reads_before) :]  # never read
    assert await rig.sees("b")
    assert (counts["failed"], counts["refused"], counts["deleted"]) == (1, 1, 1)
    assert "skipped_concurrent" not in counts  # the refused item was never a missing one
    assert await count(rig, "assets") == 3  # nothing for the refused id
    await no_canary_in_any_row(rig)


async def test_a_refused_collection_is_not_written_and_its_items_get_none(
    srig: tuple[Rig, Scripted],
) -> None:
    rig, connector = srig
    rig.backend.collection("c1", "Docs")
    rig.backend.add("a", "docs/a.txt", b"alpha", principals=[rig.principal("g")], collection="c1")
    rig.backend.add("n", "docs/n.txt", b"new", principals=[rig.principal("g")], collection="c1")
    rig.backend.events.pop()  # n: only discover lists it
    await rig.sync()
    collections = await count(rig, "collections")

    def edit(found: Discovery) -> Discovery:
        renamed = DiscoveredCollection("c2", "Wiki")
        object.__setattr__(renamed, "name", SURROGATE)
        items = [dataclasses.replace(i, collection_id="c2") for i in found.items]
        result = Discovery([*found.collections, DiscoveredCollection("c2", "x")], items)
        object.__setattr__(result, "collections", (*found.collections, renamed))
        return result

    connector.edit_discovery = edit
    await rig.reconcile()
    assert (await rig.runs())[-1][1] == "succeeded"
    assert await count(rig, "collections") == collections  # c2 is never written
    assert await rig.current_evidence("a") == ("error", [])
    assert not await rig.sees("a")
    new = await rig.one(
        "SELECT collection_id FROM assets WHERE source_id = %s AND external_id = 'n'",
        rig.source_id,
    )
    assert new is None  # created by the failure record, without a collection


async def test_a_nul_collection_id_writes_no_collection(srig: tuple[Rig, Scripted]) -> None:
    """Mutation (15) in reconcile: pass a refused collection id to ``collection_of``."""
    rig, connector = srig
    rig.add("a", b"alpha", "g")
    await rig.sync()
    collections = await count(rig, "collections")
    connector.edit_discovery = editing("a", lambda i: swapped(i, "collection_id", NUL))
    await rig.reconcile()
    assert (await rig.runs())[-1][1] == "succeeded"
    assert await count(rig, "collections") == collections
    assert await rig.current_evidence("a") == ("error", [])


async def test_a_new_listed_item_with_a_refused_path_gets_no_asset(
    srig: tuple[Rig, Scripted],
) -> None:
    """PR #140 review: counted refused, no asset, as in a sync."""
    rig, connector = srig

    def edit(found: Discovery) -> Discovery:
        ref = ItemRef("n", "docs/n.txt", "r")
        object.__setattr__(ref, "path", NUL)
        item = DiscoveredItem(ItemRef("n", "docs/n.txt", "r"), None, "available")
        object.__setattr__(item, "ref", ref)
        result = Discovery([], [])
        object.__setattr__(result, "items", (item,))
        return result

    connector.edit_discovery = edit
    await rig.reconcile()
    _, status, counts = (await rig.runs())[-1]
    assert (status, counts["refused"]) == ("succeeded", 1)
    assert await count(rig, "assets") == 0


FIELDS = [
    *[f"ref.{name}" for name, _, _ in connector_text.TEXT_FIELDS[ItemRef]],
    *[name for name, _, _ in connector_text.TEXT_FIELDS[DiscoveredItem]],
]


def bound_of(field: str) -> int:
    cls = ItemRef if field.startswith("ref.") else DiscoveredItem
    return {n: b for n, b, _ in connector_text.TEXT_FIELDS[cls]}[field.removeprefix("ref.")]


@pytest.mark.parametrize("which", ["nul", "surrogate", "over"])
@pytest.mark.parametrize("field", FIELDS)
async def test_each_discovered_item_field_refuses_its_entry(
    srig: tuple[Rig, Scripted], field: str, which: str
) -> None:
    """Mutation (1), one per field of a discovered item."""
    rig, connector = srig
    rig.add("a", b"alpha", "g")
    rig.add("m", b"missing", "g")
    await rig.sync()
    rig.backend.delete("m")
    rig.backend.events.pop()
    value = {"nul": NUL, "surrogate": SURROGATE, "over": over(bound_of(field))}[which]

    def edit(item: DiscoveredItem) -> DiscoveredItem:
        if field.startswith("ref."):
            return swapped(item, "ref", swapped(item.ref, field[4:], value))
        if field == "reason":
            return swapped(swapped(item, "reason", value), "status", "skipped")
        return swapped(item, field, value)

    connector.edit_discovery = editing("a", edit)
    await rig.reconcile()
    _, status, counts = (await rig.runs())[-1]
    assert status == "succeeded"
    assert (await rig.asset("m"))[2] is True
    if field == "ref.external_id":
        assert counts["refused"] == 1
        assert (await rig.asset("a"))[2] is True  # "a" itself was not listed: missing (D13)
    else:
        assert (await rig.asset("a"))[2] is False
        assert await rig.current_evidence("a") == ("error", [])
        assert not await rig.sees("a")
    await no_canary_in_any_row(rig)
