"""Connector results built again from their fields (used by ``CheckedConnector``).

A value type validates on construction, but a connector holds the instance it returns and can
alter it afterwards (``object.__setattr__`` on a frozen dataclass). So the core never hands on a
connector's own instance: every result, and every value nested in it, is constructed again here,
and every construction rule of ``brain.core.connector_values`` runs on what the core uses.

Anything that cannot be rebuilt is a :class:`ContractViolation` with fixed text: no value of the
result is ever put in the message.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

from brain.core.connector_errors import ContractViolation, InvalidValue
from brain.core.connector_fields import as_tuple
from brain.core.connector_values import (
    Change,
    ChangeBatch,
    Checkpoint,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemRef,
)


def _each[T](values: object, item_type: type[T], what: str) -> tuple[T, ...]:
    """``values`` as a tuple whose members are exactly ``item_type``, else :class:`InvalidValue`."""
    return as_tuple(values, item_type, what)  # type: ignore[return-value]  # types checked there


def _ref(ref: object) -> ItemRef:
    if type(ref) is not ItemRef:
        raise InvalidValue("ref must be an ItemRef")
    return dataclasses.replace(ref)


def _rebuilt[T](build: Callable[[], T], message: str) -> T:
    try:
        return build()
    except (ValueError, TypeError, AttributeError):
        # A field that is invalid, of the wrong type or removed: keep none of the original text.
        raise ContractViolation(message) from None


def _change_batch(batch: ChangeBatch) -> ChangeBatch:
    changes = _each(batch.changes, Change, "changes")
    checkpoint = batch.next_checkpoint
    if type(checkpoint) is not Checkpoint:
        raise InvalidValue("next_checkpoint must be a Checkpoint")
    return ChangeBatch(
        tuple(dataclasses.replace(change) for change in changes),
        Checkpoint(checkpoint.value),
        batch.complete,
    )


def _discovery(discovery: Discovery) -> Discovery:
    collections = _each(discovery.collections, DiscoveredCollection, "collections")
    items = _each(discovery.items, DiscoveredItem, "items")
    return Discovery(
        tuple(dataclasses.replace(collection) for collection in collections),
        tuple(dataclasses.replace(item, ref=_ref(item.ref)) for item in items),
    )


def _fetched(item: FetchedItem) -> FetchedItem:
    # The content hash is computed again by the constructor, never copied.
    return dataclasses.replace(item, ref=_ref(item.ref))


def change_batch(batch: ChangeBatch) -> ChangeBatch:
    """A new batch with every :class:`Change` and the checkpoint built again."""
    return _rebuilt(lambda: _change_batch(batch), "changes returned an invalid batch")


def discovery(result: Discovery) -> Discovery:
    """A new discovery with every collection, item and item ref built again."""
    return _rebuilt(lambda: _discovery(result), "discover returned an invalid discovery")


def fetched(item: FetchedItem) -> FetchedItem:
    """A new item, its ref built again and its content hash recomputed."""
    return _rebuilt(lambda: _fetched(item), "fetch returned an invalid item")
