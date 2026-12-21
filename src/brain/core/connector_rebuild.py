"""Connector results built again from their fields (used by ``CheckedConnector``).

A value type validates on construction, but a connector holds the instance it returns and can
alter it afterwards (``object.__setattr__`` on a frozen dataclass). So the core never hands on a
connector's own instance: every result, and every value nested in it, is constructed again here,
and every construction rule of ``brain.core.connector_values`` runs on what the core uses.

Every value is built by calling its class with the values of the fields of
``dataclasses.fields(<the class>)``, each read from the instance's own ``__dict__``: never
``dataclasses.replace(<instance>)``, which reads the field list from the instance, where a
connector can shadow ``__dataclass_fields__``. A field missing from the instance (deleted with
``object.__delattr__``) is refused, never replaced by the class default.

Anything that cannot be rebuilt is a :class:`ContractViolation` with fixed text: no value of the
result is ever put in the message.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

from brain.core import guard_exceptions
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


def _field_values(value: object, cls: type[DataclassInstance]) -> dict[str, object]:
    """The init fields of ``dataclasses.fields(cls)``, read from ``value``'s own ``__dict__``.

    ``value`` must be exactly ``cls``. The field list is the class's, never the instance's; a field
    the instance does not hold is :class:`InvalidValue`, not the class default.
    """
    if type(value) is not cls:
        raise InvalidValue("a value is not of its contract type")
    own = object.__getattribute__(value, "__dict__")
    if type(own) is not dict:
        raise InvalidValue("a value has no plain field mapping")
    found: dict[str, object] = {}
    for spec in dataclasses.fields(cls):  # the class's own field list, never the instance's
        if not spec.init:
            continue  # computed by the constructor (FetchedItem.content_hash), never copied
        if spec.name not in own:
            raise InvalidValue("a value is missing a field")
        found[spec.name] = own[spec.name]
    return found


def _built[T: DataclassInstance](
    value: object, cls: type[T], **nested: Callable[[object], object]
) -> T:
    """A new ``cls`` from ``value``'s fields; each field named in ``nested`` built again by it."""
    fields = _field_values(value, cls)
    for name, build in nested.items():
        fields[name] = build(fields[name])
    return cls(**fields)


def _ref(ref: object) -> ItemRef:
    return _built(ref, ItemRef)


def _rebuilt[T](build: Callable[[], T], message: str) -> T:
    """``build()``, or :class:`ContractViolation` with ``message`` for what it raises.

    Any ``Exception``, not only ``ValueError``: a connector can swap a field for an object whose
    own methods raise (a key whose ``__eq__`` raises with a value in its text). A ``BaseException``
    that is not an ``Exception`` is decided by :func:`brain.core.guard_exceptions.propagates`:
    cancellation and interpreter exits propagate unchanged, anything else (a custom subclass,
    ``GeneratorExit``, a group) becomes the violation unless the surrounding task is being
    cancelled. This guard has no time-out of its own. The violation is raised outside the
    ``except`` block, so the original is neither its cause nor its context.
    """
    try:
        return build()
    except BaseException as error:
        if guard_exceptions.propagates(error, guard_exceptions.cancelling()):
            raise
    raise ContractViolation(message) from None


def _change_batch(batch: ChangeBatch) -> ChangeBatch:
    changes = _each(batch.changes, Change, "changes")
    checkpoint = batch.next_checkpoint
    if type(checkpoint) is not Checkpoint:
        raise InvalidValue("next_checkpoint must be a Checkpoint")
    return ChangeBatch(
        tuple(_built(change, Change) for change in changes),
        Checkpoint(checkpoint.value),
        batch.complete,
    )


def _discovery(discovery: Discovery) -> Discovery:
    collections = _each(discovery.collections, DiscoveredCollection, "collections")
    items = _each(discovery.items, DiscoveredItem, "items")
    return Discovery(
        tuple(_built(collection, DiscoveredCollection) for collection in collections),
        tuple(_built(item, DiscoveredItem, ref=_ref) for item in items),
    )


def _fetched(item: FetchedItem) -> FetchedItem:
    # The content hash is computed again by the constructor, never copied.
    return _built(item, FetchedItem, ref=_ref)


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
