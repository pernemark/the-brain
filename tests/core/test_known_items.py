"""The contract surface of the known-items view (M04-15 criteria 1, 2 bounds). Synthetic data."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import pytest

from brain.core import connector_api, known_binding
from brain.core.connector_api import (
    MAX_KEY_BYTES,
    MAX_KNOWN_LOOKUP,
    MAX_KNOWN_PAGE,
    InvalidValue,
    KnownItem,
    KnownItems,
    KnownItemsUnavailable,
)
from brain.core.connector_errors import ConnectorError
from brain.testing.connector_contract_known import KitView
from brain.testing.fake_connector import make_source

pytestmark = pytest.mark.anyio


class Str(str):
    pass


class Sub(KnownItems):
    pass


class Duck:
    source_id = None
    available = False


class Untouchable:
    """A connection opener that must never be used."""

    opened = 0

    def __call__(self) -> Any:
        @asynccontextmanager
        async def opened() -> AsyncIterator[Any]:
            type(self).opened += 1
            raise AssertionError("a query was attempted")
            yield  # pragma: no cover

        return opened()


def test_connector_api_re_exports_the_surface() -> None:
    for name in (
        "KnownItem",
        "KnownItems",
        "KnownItemsUnavailable",
        "MAX_KNOWN_LOOKUP",
        "MAX_KNOWN_PAGE",
    ):
        assert name in connector_api.__all__
    assert (MAX_KNOWN_LOOKUP, MAX_KNOWN_PAGE) == (1000, 1000)
    assert issubclass(KnownItemsUnavailable, ConnectorError)
    assert "known_binding" not in dir(connector_api)


async def test_the_default_view_is_this_sources_and_every_read_raises() -> None:
    source = make_source()
    assert source.known.source_id == source.id
    assert not source.known.available
    for _ in range(2):
        with pytest.raises(KnownItemsUnavailable, match=r"^the known items are not available$"):
            await source.known.lookup(["a"])
        with pytest.raises(KnownItemsUnavailable):
            await source.known.lookup([])
        with pytest.raises(KnownItemsUnavailable):
            await source.known.live_after(None, 1)


def test_source_refuses_anything_but_its_own_view() -> None:
    source = make_source()
    for view in (Sub(source.id), Duck(), None):
        with pytest.raises(InvalidValue, match=r"^known must be the core's KnownItems$"):
            dataclasses.replace(source, known=view)  # type: ignore[arg-type]
    other = KnownItems(uuid4(), KitView())
    with pytest.raises(InvalidValue, match=r"^the known items view was built for another source$"):
        dataclasses.replace(source, known=other)
    with pytest.raises(InvalidValue):
        dataclasses.replace(source, known=KnownItems(uuid4()))  # an unavailable view of another
    own = KnownItems(source.id, KitView())
    assert dataclasses.replace(source, known=own).known is own


def test_a_view_that_reads_must_name_its_source() -> None:
    with pytest.raises(InvalidValue):
        KnownItems(None, KitView())


async def test_repr_names_the_source_only() -> None:
    source = make_source()
    view = KitView()
    view.apply(
        [connector_api.Change("added", "secret-id", "k1", "secret/path.txt", "rev")],
    )
    shown = dataclasses.replace(source, known=KnownItems(source.id, view))
    for text in (repr(shown.known), str(shown.known)):
        assert text == f"<KnownItems {source.id}>"


def test_known_item_is_frozen_and_exact() -> None:
    item = KnownItem("a", "p", False, None, None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        item.path = "q"  # type: ignore[misc]
    bad: list[tuple[Any, ...]] = [
        (Str("a"), "p", False, None, None),
        ("a", Str("p"), False, None, None),
        ("a", "p", 0, None, None),
        ("a", "p", False, Str("r"), None),
        ("a", "p", False, None, 1),
    ]
    for values in bad:
        with pytest.raises(InvalidValue):
            KnownItem(*values)


@pytest.mark.parametrize(
    "ids",
    [
        ["x"] * (MAX_KNOWN_LOOKUP + 1),
        [1],
        [Str("a")],
        ["a\x00b"],
        ["\ud800"],
        ["x" * (MAX_KEY_BYTES + 1)],
        "abc",
        b"abc",
        {"a": 1},
        {"a"},
        None,
        3,
    ],
    ids=[
        "over the bound",
        "int",
        "str subclass",
        "NUL",
        "surrogate",
        "too long",
        "a str",
        "bytes",
        "dict",
        "set",
        "none",
        "number",
    ],
)
async def test_bad_lookup_arguments_raise_before_any_query(ids: Any) -> None:
    Untouchable.opened = 0
    source = make_source()
    async with known_binding.viewing(source, Untouchable()) as bound:
        with pytest.raises(InvalidValue):
            await bound.known.lookup(ids)
    assert Untouchable.opened == 0


@pytest.mark.parametrize(
    ("after", "limit"),
    [
        (None, 0),
        (None, MAX_KNOWN_PAGE + 1),
        (None, True),
        (None, 1.0),
        (1, 1),
        (Str("a"), 1),
        ("a\x00", 1),
    ],
    ids=["zero", "over", "bool", "float", "int after", "str subclass after", "NUL after"],
)
async def test_bad_page_arguments_raise_before_any_query(after: Any, limit: Any) -> None:
    Untouchable.opened = 0
    async with known_binding.viewing(make_source(), Untouchable()) as bound:
        with pytest.raises(InvalidValue):
            await bound.known.live_after(after, limit)
    assert Untouchable.opened == 0


async def test_the_view_accepts_exactly_the_bounds() -> None:
    source = make_source()
    view = KitView()
    view.apply([connector_api.Change("added", "a", "k1", "a.txt", "r")])
    known = dataclasses.replace(source, known=KnownItems(source.id, view)).known
    found = await known.lookup(["a"] + [f"i{n}" for n in range(MAX_KNOWN_LOOKUP - 1)])
    assert list(found) == ["a"]
    assert list(await known.lookup(("a",) * MAX_KNOWN_LOOKUP)) == ["a"]
    assert [i.external_id for i in await known.live_after(None, MAX_KNOWN_PAGE)] == ["a"]
