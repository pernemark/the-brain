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
from brain.core.connector_evidence import PermissionEvidence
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

FORGED_HASH = "fetch returned a content hash that is not the content's"


def _each[T](values: object, item_type: type[T], what: str) -> tuple[T, ...]:
    """``values`` as a tuple whose members are exactly ``item_type``, else :class:`InvalidValue`."""
    return as_tuple(values, item_type, what)  # type: ignore[return-value]  # types checked there


def _ref(ref: object) -> ItemRef:
    if type(ref) is not ItemRef:
        raise InvalidValue("ref must be an ItemRef")
    return dataclasses.replace(ref)


def _rebuilt[T](build: Callable[[], T], message: str) -> T:
    """``build()``, or :class:`ContractViolation` with ``message`` for any exception it raises.

    Any ``Exception``, not only ``ValueError``: a connector can swap a field for an object whose
    own methods raise (a list subclass whose ``__iter__`` raises with a value in its text). The
    violation is raised outside the ``except`` block, so the original is neither its cause nor its
    context. ``BaseException`` (cancellation, interrupts) passes through.
    """
    try:
        return build()
    except Exception:
        pass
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


def _same_hash(given: FetchedItem, rebuilt: FetchedItem) -> bool:
    supplied = given.content_hash
    return type(supplied) is str and supplied == rebuilt.content_hash


def _evidence(result: PermissionEvidence) -> PermissionEvidence:
    return PermissionEvidence(result.principals, result.read_at)


def change_batch(batch: ChangeBatch) -> ChangeBatch:
    """A new batch with every :class:`Change` and the checkpoint built again."""
    return _rebuilt(lambda: _change_batch(batch), "changes returned an invalid batch")


def discovery(result: Discovery) -> Discovery:
    """A new discovery with every collection, item and item ref built again."""
    return _rebuilt(lambda: _discovery(result), "discover returned an invalid discovery")


def fetched(item: FetchedItem) -> FetchedItem:
    """A new item, its ref built again and its content hash recomputed; the hash the connector's
    item carries must be exactly that one."""
    rebuilt = _rebuilt(lambda: _fetched(item), "fetch returned an invalid item")
    if not _rebuilt(lambda: _same_hash(item, rebuilt), FORGED_HASH):
        raise ContractViolation(FORGED_HASH) from None
    return rebuilt


def evidence(result: PermissionEvidence) -> PermissionEvidence:
    """New evidence: every principal parsed again from its string, ``read_at`` checked again."""
    return _rebuilt(lambda: _evidence(result), "permissions returned invalid evidence")
