"""The guard and the kit apply the one text predicate per entry (``docs/work/M02-15.md``).

For every text field of every value a connector returns, with NUL, a lone surrogate and one byte
over the field's bound: ``CheckedConnector`` refuses that entry only (a refused entry beside the
valid ones, in the batch's order) and never hands on the refused value; a refused checkpoint or
fetched item refuses the whole result. The kit fails with rule ``text-value`` and names no value.
Synthetic values only; no database.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

import pytest

from brain.core import connector_text, text_policy
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ContractViolation,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    InvalidValue,
    ItemRef,
    Registry,
    SeenItem,
    Source,
)
from brain.core.connector_refusals import RefusedChange, RefusedCollection, RefusedItem
from brain.core.text_policy import REFUSED_PREFIX, replacement_key
from brain.testing.connector_contract import ContractFailure, run_contract
from brain.testing.fake_connector import FakeBackend, FakeConnector, make_source
from brain.testing.fake_scenario import standard_scenario

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-TEXT"
MARKER = "ZZ-REFUSED"


def bad_values(bound: int) -> dict[str, str]:
    return {
        "nul": f"{CANARY}\x00",
        "surrogate": f"{CANARY}{chr(0xD800)}",
        "over": CANARY + "a" * (bound + 1 - len(CANARY)),  # one byte over the bound
    }


def cases(cls: type, prefix: str = "") -> list[Any]:
    found = []
    for name, bound, _ in connector_text.TEXT_FIELDS[cls]:
        for label, value in bad_values(bound).items():
            found.append(pytest.param(prefix + name, value, id=f"{cls.__name__}.{name}-{label}"))
    return found


def with_value(value: Any, field: str, bad: object) -> Any:
    """``value`` with ``field`` set to ``bad``: built normally where the constructor allows it,
    otherwise swapped in with ``object.__setattr__``."""
    try:
        return dataclasses.replace(value, **{field: bad})
    except InvalidValue:
        copy = dataclasses.replace(value)
        object.__setattr__(copy, field, bad)
        return copy


class Scripted(FakeConnector):
    batch: ChangeBatch | None = None
    discovery: Discovery | None = None
    item: FetchedItem | None = None

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        assert self.batch is not None
        return self.batch

    async def discover(self, source: Source) -> Discovery:
        assert self.discovery is not None
        return self.discovery

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        assert self.item is not None
        return self.item


def checked(**script: Any) -> Any:
    registry = Registry()
    connector = Scripted(FakeBackend())
    for name, value in script.items():
        setattr(connector, name, value)
    registry.register("fake", lambda: connector)
    return registry.get("fake")()


def good_change(ext: str, kind: str = "changed") -> Change:
    if kind == "deleted":
        return Change("deleted", ext, f"k-{ext}")
    return Change(kind, ext, f"k-{ext}", f"docs/{ext}.md", f"r-{ext}", f"T {ext}", "c1")  # type: ignore[arg-type]


def holds_no_refused_value(entry: object, bad: str) -> None:
    assert bad not in repr(entry)
    for field in dataclasses.fields(entry):  # type: ignore[arg-type]
        assert getattr(entry, field.name) != bad


# --- the guard: changes ----------------------------------------------------------------------


@pytest.mark.parametrize(("field", "bad"), cases(Change))
async def test_a_change_with_refused_text_is_refused_alone(field: str, bad: str) -> None:
    middle = with_value(good_change("y"), field, bad)
    batch = ChangeBatch([good_change("x"), middle, good_change("z")], Checkpoint("7"), True)
    result = await checked(batch=batch).changes(make_source(), None)
    assert [c.external_id for c in result.changes] == ["x", "z"]  # not the whole batch
    assert [type(e) for e in result.entries] == [Change, RefusedChange, Change]  # in order
    [refused] = result.refused
    assert refused.refused == (field,)
    assert refused.kind == "changed"
    holds_no_refused_value(refused, bad)
    if field == "external_id":
        assert refused.external_id is None
    else:
        assert refused.external_id == "y"
    if field == "change_key":
        assert refused.change_key is None
        assert refused.key == replacement_key("changed", bad, "7", 1)
    else:
        assert refused.key == "k-y"
    assert refused.collection_id == (None if field == "collection_id" else "c1")
    assert refused.path == (None if field == "path" else "docs/y.md")
    assert refused.source_revision == (None if field == "source_revision" else "r-y")


async def test_a_refused_deleted_keeps_its_kind_and_gets_a_kind_specific_key() -> None:
    bad = f"{CANARY}\x00"
    batch = ChangeBatch(
        [with_value(good_change("k1", "deleted"), "change_key", bad)], Checkpoint("1"), True
    )
    [refused] = (await checked(batch=batch).changes(make_source(), None)).refused
    assert (refused.kind, refused.external_id) == ("deleted", "k1")
    assert refused.key == replacement_key("deleted", bad, "1", 0)
    assert refused.key != replacement_key("changed", bad, "1", 0)


@pytest.mark.parametrize("key", [f"{REFUSED_PREFIX}abc", REFUSED_PREFIX])
async def test_a_connector_key_with_the_reserved_prefix_is_refused(key: str) -> None:
    """Mutation (16): accept a connector ``change_key`` with the ``refused:`` prefix."""
    batch = ChangeBatch([Change("deleted", "a", key)], Checkpoint("1"), True)
    result = await checked(batch=batch).changes(make_source(), None)
    assert result.changes == ()
    [refused] = result.refused
    assert refused.refused == ("change_key",)
    assert refused.key == replacement_key("deleted", key, "1", 0)
    assert refused.key != key


async def test_a_key_that_is_not_a_str_gets_a_position_key() -> None:
    change = with_value(good_change("y"), "change_key", 5)
    batch = ChangeBatch([good_change("x"), change], Checkpoint("9"), True)
    [refused] = (await checked(batch=batch).changes(make_source(), None)).refused
    assert refused.key == replacement_key("changed", None, "9", 1)


@pytest.mark.parametrize(("field", "bad"), cases(Checkpoint))
async def test_a_refused_checkpoint_refuses_the_whole_batch(field: str, bad: str) -> None:
    checkpoint = Checkpoint("1")
    object.__setattr__(checkpoint, field, bad)
    batch = ChangeBatch([good_change("x")], checkpoint, True)
    with pytest.raises(ContractViolation) as info:
        await checked(batch=batch).changes(make_source(), None)
    assert str(info.value) == "changes returned an invalid batch"
    assert info.value.__context__ is None


# --- the guard: discover ---------------------------------------------------------------------


def good_item(ext: str, collection: str | None = "c1") -> DiscoveredItem:
    return DiscoveredItem(ItemRef(ext, f"docs/{ext}.md", f"r-{ext}"), collection, "available")


def discovery_with(item: DiscoveredItem, *collections: DiscoveredCollection) -> Discovery:
    found = Discovery(
        [DiscoveredCollection("c1", "Docs"), *collections],
        [good_item("x"), good_item("z")],
    )
    object.__setattr__(found, "items", (found.items[0], item, found.items[1]))
    return found


@pytest.mark.parametrize(("field", "bad"), [*cases(ItemRef, "ref."), *cases(DiscoveredItem)])
async def test_a_discovered_item_with_refused_text_is_refused_alone(field: str, bad: str) -> None:
    item = good_item("y")
    if field.startswith("ref."):
        item = with_value(item, "ref", with_value(item.ref, field[4:], bad))
    elif field == "reason":
        item = with_value(with_value(item, "status", "skipped"), "reason", bad)
    else:
        item = with_value(item, field, bad)
    result = await checked(discovery=discovery_with(item)).discover(make_source())
    assert [i.ref.external_id for i in result.items] == ["x", "z"]
    assert [c.external_id for c in result.collections] == ["c1"]
    [refused] = result.refused_items
    assert refused.refused == (field.removeprefix("ref."),)
    holds_no_refused_value(refused, bad)
    assert refused.external_id == (None if field == "ref.external_id" else "y")


@pytest.mark.parametrize(("field", "bad"), cases(DiscoveredCollection))
async def test_a_refused_collection_is_not_handed_on_nor_are_its_items(
    field: str, bad: str
) -> None:
    collection = with_value(DiscoveredCollection("c2", "Wiki"), field, bad)
    named = collection.external_id
    found = Discovery(
        [DiscoveredCollection("c1", "Docs"), collection],
        [good_item("x"), good_item("y", named)],
    )
    result = await checked(discovery=found).discover(make_source())
    assert [c.external_id for c in result.collections] == ["c1"]
    [refused_collection] = result.refused_collections
    assert type(refused_collection) is RefusedCollection
    assert refused_collection.refused == (field,)
    holds_no_refused_value(refused_collection, bad)
    [refused_item] = result.refused_items
    assert type(refused_item) is RefusedItem
    assert (refused_item.external_id, refused_item.collection_id) == ("y", None)
    assert refused_item.refused == ("collection_id",)
    assert [i.ref.external_id for i in result.items] == ["x"]


async def test_a_refused_item_and_a_valid_item_with_one_id_refuse_the_whole_discovery() -> None:
    item = with_value(good_item("x"), "reason", f"{CANARY}\x00")
    found = Discovery([DiscoveredCollection("c1", "Docs")], [good_item("x")])
    object.__setattr__(found, "items", (found.items[0], item))
    with pytest.raises(ContractViolation):
        await checked(discovery=found).discover(make_source())


# --- the guard: fetch (criterion 4 d) ---------------------------------------------------------


def good_fetched() -> FetchedItem:
    from datetime import UTC, datetime

    return FetchedItem(
        ItemRef("a", "docs/a.md", "r1"),
        "r1",
        b"alpha",
        "text/plain",
        "A",
        "docs/a.md",
        "https://example.invalid/a",
        "someone",
        datetime.now(UTC),
    )


@pytest.mark.parametrize(("field", "bad"), [*cases(FetchedItem), *cases(ItemRef, "ref.")])
async def test_a_fetched_item_with_refused_text_is_a_contract_violation(
    field: str, bad: str
) -> None:
    item = good_fetched()
    if field.startswith("ref."):
        object.__setattr__(item, "ref", with_value(item.ref, field[4:], bad))
    else:
        object.__setattr__(item, field, bad)
    with pytest.raises(ContractViolation) as info:
        await checked(item=item).fetch(make_source(), ItemRef("a"))
    assert str(info.value) == "fetch returned an invalid item"
    assert CANARY not in repr(info.value)


# --- one predicate: a patch of text_policy.text_ok is seen at the guard -----------------------


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> None:
    original = text_policy.text_ok

    def refusing_marker(value: object, max_bytes: int) -> bool:
        return original(value, max_bytes) and not (type(value) is str and MARKER in value)

    monkeypatch.setattr(text_policy, "text_ok", refusing_marker)


@pytest.mark.usefixtures("patched")
@pytest.mark.parametrize("field", [name for name, _, _ in connector_text.TEXT_FIELDS[Change]])
async def test_the_guard_calls_the_one_predicate_for_changes(field: str) -> None:
    """Mutation (8): an inline copy of the predicate at the guard does not see the patch."""
    value = f"docs/{MARKER}.md" if field == "path" else MARKER
    batch = ChangeBatch([with_value(good_change("y"), field, value)], Checkpoint("1"), True)
    [refused] = (await checked(batch=batch).changes(make_source(), None)).refused
    assert refused.refused == (field,)


@pytest.mark.usefixtures("patched")
@pytest.mark.parametrize(
    "field",
    [
        *[f"ref.{name}" for name, _, _ in connector_text.TEXT_FIELDS[ItemRef]],
        *[name for name, _, _ in connector_text.TEXT_FIELDS[DiscoveredItem]],
        *[f"collection.{name}" for name, _, _ in connector_text.TEXT_FIELDS[DiscoveredCollection]],
    ],
)
async def test_the_guard_calls_the_one_predicate_for_discover(field: str) -> None:
    value = f"docs/{MARKER}.md" if field == "ref.path" else MARKER
    item = good_item("y", "c2")
    collection = DiscoveredCollection("c2", "Wiki")
    if field.startswith("ref."):
        item = with_value(item, "ref", with_value(item.ref, field[4:], value))
    elif field == "reason":
        item = dataclasses.replace(item, status="skipped", reason=value)
    elif field == "canonical_url":
        item = with_value(item, field, f"https://example.invalid/{MARKER}")
    elif field == "collection_id":
        item = dataclasses.replace(item, collection_id=value)
        collection = DiscoveredCollection(value, "Wiki")
    elif field == "collection.external_id":
        collection = DiscoveredCollection(value, "Wiki")
        item = dataclasses.replace(item, collection_id=value)
    elif field == "collection.history":
        collection = with_value(collection, "history", value)
    else:
        collection = DiscoveredCollection("c2", value)
    found = Discovery([DiscoveredCollection("c1", "Docs"), collection], [good_item("x"), item])
    result = await checked(discovery=found).discover(make_source())
    assert [i.ref.external_id for i in result.items] == ["x"]
    assert len(result.refused_items) == 1


@pytest.mark.usefixtures("patched")
@pytest.mark.parametrize(
    "field",
    [
        *[name for name, _, _ in connector_text.TEXT_FIELDS[FetchedItem]],
        *[f"ref.{name}" for name, _, _ in connector_text.TEXT_FIELDS[ItemRef]],
        "checkpoint",
    ],
)
async def test_the_guard_calls_the_one_predicate_for_whole_values(field: str) -> None:
    if field == "checkpoint":
        batch = ChangeBatch([], Checkpoint(MARKER), True)
        with pytest.raises(ContractViolation):
            await checked(batch=batch).changes(make_source(), None)
        return
    value: str = {
        "path": f"docs/{MARKER}.md",
        "canonical_url": f"https://example.invalid/{MARKER}",
    }.get(field.removeprefix("ref."), MARKER)
    item = good_fetched()
    if field.startswith("ref."):
        item = with_value(item, "ref", with_value(item.ref, field[4:], value))
    else:
        item = with_value(item, field, value)
    with pytest.raises(ContractViolation):
        await checked(item=item).fetch(make_source(), ItemRef(item.ref.external_id))


# --- the kit: rule text-value (criterion 8) --------------------------------------------------


def setting_change(field: str, value: object) -> type[FakeConnector]:
    class Sets(FakeConnector):
        def change_of(self, event: Any) -> Change:
            change = super().change_of(event)
            object.__setattr__(change, field, value)
            return change

    return Sets


def setting_discovered(field: str, value: object) -> type[FakeConnector]:
    class Sets(FakeConnector):
        async def discover(self, source: Source) -> Discovery:
            discovery = await super().discover(source)
            if field.startswith("collection."):
                object.__setattr__(discovery.collections[0], field[11:], value)
            elif field.startswith("ref."):
                object.__setattr__(discovery.items[0].ref, field[4:], value)
            else:
                object.__setattr__(discovery.items[0], field, value)
            return discovery

    return Sets


def setting_fetched(field: str, value: object) -> type[FakeConnector]:
    class Sets(FakeConnector):
        async def fetch(self, source: Source, item_ref: ItemRef) -> Any:
            item = await super().fetch(source, item_ref)
            if field.startswith("ref."):
                ref = dataclasses.replace(item.ref)
                object.__setattr__(ref, field[4:], value)
                object.__setattr__(item, "ref", ref)
            else:
                object.__setattr__(item, field, value)
            return item

    return Sets


async def kit_failure(cls: type[FakeConnector]) -> ContractFailure:
    backend = FakeBackend()
    with pytest.raises(ContractFailure) as info:
        await run_contract(lambda: cls(backend, page_size=2), standard_scenario(backend))
    return info.value


async def test_the_kit_fails_a_nul_title_without_naming_it() -> None:
    failure = await kit_failure(setting_fetched("title", f"{CANARY}\x00"))
    assert failure.rule == "text-value"
    assert str(failure).startswith("[text-value] the fetched item.title of ")
    assert CANARY not in str(failure)


async def test_the_kit_fails_an_over_long_external_id_without_naming_it() -> None:
    long_id = CANARY + "a" * text_policy.MAX_KEY_BYTES

    class LongId(FakeConnector):
        def change_of(self, event: Any) -> Change:
            change = super().change_of(event)
            return dataclasses.replace(change, external_id=long_id)

    failure = await kit_failure(LongId)
    assert failure.rule == "text-value"
    assert "external_id" in str(failure)
    assert CANARY not in str(failure)
    assert "an item the scenario does not name" in str(failure)


async def test_the_kit_names_a_scenario_id_but_not_the_value() -> None:
    failure = await kit_failure(setting_change("title", f"{CANARY}\x00"))
    assert str(failure) == "[text-value] a change.title of 'a' is not text the core accepts"


async def test_the_kit_fails_a_reserved_key_prefix() -> None:
    failure = await kit_failure(setting_change("change_key", f"{REFUSED_PREFIX}x"))
    assert (failure.rule, "change_key" in str(failure)) == ("text-value", True)


KIT_FIELDS = [
    *[("change", name) for name, _, _ in connector_text.TEXT_FIELDS[Change]],
    ("change", "checkpoint"),
    *[("discover", f"ref.{name}") for name, _, _ in connector_text.TEXT_FIELDS[ItemRef]],
    *[("discover", name) for name, _, _ in connector_text.TEXT_FIELDS[DiscoveredItem]],
    *[
        ("discover", f"collection.{name}")
        for name, _, _ in connector_text.TEXT_FIELDS[DiscoveredCollection]
    ],
    *[("fetch", name) for name, _, _ in connector_text.TEXT_FIELDS[FetchedItem]],
    *[("fetch", f"ref.{name}") for name, _, _ in connector_text.TEXT_FIELDS[ItemRef]],
]


def kit_connector(where: str, field: str, value: str) -> type[FakeConnector]:
    if where == "change" and field == "checkpoint":

        class SetsCheckpoint(FakeConnector):
            async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
                batch = await super().changes(source, checkpoint)
                object.__setattr__(batch.next_checkpoint, "value", value)
                return batch

        return SetsCheckpoint
    make: Callable[[str, object], type[FakeConnector]] = {
        "change": setting_change,
        "discover": setting_discovered,
        "fetch": setting_fetched,
    }[where]
    return make(field, value)


@pytest.mark.parametrize(("where", "field"), KIT_FIELDS, ids=[f"{w}-{f}" for w, f in KIT_FIELDS])
async def test_the_kit_refuses_every_field_with_nul(where: str, field: str) -> None:
    """Mutation (1) in the kit: drop one field from the table and its case passes."""
    failure = await kit_failure(kit_connector(where, field, f"{CANARY}\x00"))
    assert failure.rule == "text-value", str(failure)
    named = "value" if field == "checkpoint" else field.split(".")[-1]
    assert f".{named} of " in str(failure)
    assert CANARY not in str(failure)


@pytest.mark.usefixtures("patched")
@pytest.mark.parametrize(("where", "field"), KIT_FIELDS, ids=[f"{w}-{f}" for w, f in KIT_FIELDS])
async def test_the_kit_calls_the_one_predicate(where: str, field: str) -> None:
    """Mutation (8) in the kit: an inline copy of the predicate does not see the patch."""
    value = MARKER
    if field.endswith("path"):
        value = f"docs/{MARKER}.md"
    elif field == "canonical_url":
        value = f"https://example.invalid/{MARKER}"
    failure = await kit_failure(kit_connector(where, field, value))
    assert failure.rule == "text-value", str(failure)


# --- the table: every field of criterion 2, with its bound -------------------------------------

CRITERION_2 = {
    ItemRef: {"external_id": 2048, "path": 4 * 4096, "source_revision": 2048},
    Change: {
        "external_id": 2048,
        "change_key": 2048,
        "path": 4 * 4096,
        "source_revision": 2048,
        "title": 4096,
        "collection_id": 2048,
    },
    Checkpoint: {"value": 4 * 4096},
    DiscoveredCollection: {"external_id": 2048, "name": 4096, "history": 2048},
    DiscoveredItem: {"collection_id": 2048, "reason": 4 * 200, "canonical_url": 4 * 2048},
    FetchedItem: {
        "source_revision": 2048,
        "title": 4096,
        "path": 4 * 4096,
        "canonical_url": 4 * 2048,
        "owner": 1024,
    },
    # Beside the table of M02-15: the name beside a refused size (M12-117).
    SeenItem: {
        "external_id": 2048,
        "path": 4 * 4096,
        "source_revision": 2048,
        "title": 4096,
        "canonical_url": 4 * 2048,
    },
}
TABLE_CASES = [
    pytest.param(cls, name, bound, id=f"{cls.__name__}.{name}")
    for cls, fields in CRITERION_2.items()
    for name, bound in fields.items()
]


def test_the_table_names_every_field_of_criterion_2() -> None:
    assert {cls: {n: b for n, b, _ in f} for cls, f in connector_text.TEXT_FIELDS.items()} == (
        CRITERION_2
    )


@pytest.mark.parametrize(("cls", "name", "bound"), TABLE_CASES)
def test_the_table_refuses_each_field_and_accepts_it_at_its_bound(
    cls: type, name: str, bound: int
) -> None:
    """Mutation (1), one per field: drop a field's check and its case passes the bad values."""
    good = {n: ("k" if n == "change_key" else "v") for n, _, _ in connector_text.TEXT_FIELDS[cls]}
    for value in bad_values(bound).values():
        assert connector_text.refused(good | {name: value}, cls) == (name,)
    assert connector_text.refused(good | {name: "\U0001f600" * (bound // 4)}, cls) == ()
    assert connector_text.refused(good, cls) == ()
