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

Every text field also passes the one predicate (``brain.core.text_policy`` through the table of
``brain.core.connector_text``) before anything is built. In a batch or a discovery that is checked
entry by entry: an entry with refused text is returned as a refused entry
(``brain.core.connector_refusals``) beside the valid ones, so one bad title never refuses the whole
result (``docs/work/M02-15.md`` criterion 4); a refused checkpoint, fetched item or ref refuses the
whole result. An entry whose text passes but that its constructor refuses still refuses the whole
result, as before.

Anything that cannot be rebuilt is a :class:`ContractViolation` with fixed text: no value of the
result is ever put in the message.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

from brain.core import connector_text, guard_exceptions
from brain.core.connector_errors import ContractViolation, InvalidValue
from brain.core.connector_evidence import PermissionEvidence
from brain.core.connector_fields import as_tuple, one_of
from brain.core.connector_fields import path as relative_path
from brain.core.connector_refusals import (
    CheckedBatch,
    CheckedDiscovery,
    RefusedChange,
    RefusedCollection,
    RefusedItem,
)
from brain.core.connector_values import (
    CHANGE_KINDS,
    DISCOVERY_STATUSES,
    Change,
    ChangeBatch,
    Checkpoint,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemRef,
)
from brain.core.text_policy import replacement_key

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
    """A new ``cls`` from ``value``'s fields; each field named in ``nested`` built again by it.

    Every text field of ``cls`` passes the one predicate first (``brain.core.connector_text``), or
    the whole value is :class:`InvalidValue`: used where one bad field refuses the whole result
    (a fetched item, its ref, a checkpoint). Entries of a batch or a discovery are checked one by
    one instead (:func:`_change_entry`, :func:`_item_entry`).
    """
    fields = _field_values(value, cls)
    if connector_text.refused(fields, cls):
        raise InvalidValue("a value holds text the core does not accept")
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


def _kept(fields: dict[str, object], name: str, refused: list[str]) -> str | None:
    """The field if it passed the predicate and is not blank, else None (listed as refused)."""
    value = fields[name]
    if value is None or name in refused:
        return None
    if type(value) is not str or not value.strip():
        refused.append(name)
        return None
    return value


def _kept_path(fields: dict[str, object], refused: list[str]) -> str | None:
    """The path if it passed the predicate and every path rule, else None."""
    value = _kept(fields, "path", refused)
    if value is None:
        return None
    try:
        return relative_path(value)
    except InvalidValue:
        refused.append("path")
        return None


def _change_entry(value: object, position: int, checkpoint: str) -> Change | RefusedChange:
    """A new ``Change``, or the refused entry if a text field fails the predicate."""
    fields = _field_values(value, Change)
    kind = one_of(fields["kind"], CHANGE_KINDS, "change kind")
    refused = list(connector_text.refused(fields, Change))
    if not refused:
        return Change(**fields)  # type: ignore[arg-type]  # every field checked by Change
    external_id = _kept(fields, "external_id", refused)
    change_key = _kept(fields, "change_key", refused)
    replacement = None
    if change_key is None:
        replacement = replacement_key(kind, fields["change_key"], checkpoint, position)
    return RefusedChange(
        kind,
        external_id,
        change_key,
        replacement,
        _kept_path(fields, refused),
        _kept(fields, "source_revision", refused),
        _kept(fields, "collection_id", refused),
        tuple(sorted(set(refused))),
    )


def _change_batch(batch: ChangeBatch) -> CheckedBatch:
    """The checkpoint first (a refused one refuses the whole batch), then each entry."""
    changes = _each(batch.changes, Change, "changes")
    checkpoint = _built(batch.next_checkpoint, Checkpoint)
    entries = tuple(
        _change_entry(change, position, checkpoint.value) for position, change in enumerate(changes)
    )
    valid = tuple(entry for entry in entries if type(entry) is Change)
    partial = _field_values(batch, ChangeBatch)["partial"]  # never the class default
    rebuilt = ChangeBatch(valid, checkpoint, batch.complete, partial=partial)  # type: ignore[arg-type]
    return CheckedBatch(rebuilt, entries)


def _collection_entry(value: object) -> DiscoveredCollection | RefusedCollection:
    fields = _field_values(value, DiscoveredCollection)
    refused = list(connector_text.refused(fields, DiscoveredCollection))
    if not refused:
        return DiscoveredCollection(**fields)  # type: ignore[arg-type]  # checked there
    external_id = _kept(fields, "external_id", refused)
    return RefusedCollection(external_id, tuple(sorted(set(refused))))


def _item_entry(
    value: object, known: frozenset[str], refused_ids: frozenset[str]
) -> DiscoveredItem | RefusedItem:
    """A new item, or the refused entry if a text field (its ref's included) fails the predicate
    or it names a refused collection. ``known`` holds the valid collections' ids, ``refused_ids``
    those of the refused collections whose id passed; a collection in neither is refused whole,
    as the ``Discovery`` constructor does."""
    fields = _field_values(value, DiscoveredItem)
    ref = _field_values(fields["ref"], ItemRef)
    one_of(fields["status"], DISCOVERY_STATUSES, "discovery status")
    refused = [
        *connector_text.refused(ref, ItemRef),
        *connector_text.refused(fields, DiscoveredItem),
    ]
    collection = fields["collection_id"]
    if "collection_id" not in refused and collection is not None and collection not in known:
        if collection not in refused_ids:  # exactly str: it passed the predicate
            raise InvalidValue("an item names a collection that was not discovered")
        refused.append("collection_id")  # a refused collection: the item gets none
    if not refused:
        rest = {name: value for name, value in fields.items() if name != "ref"}
        return DiscoveredItem(ItemRef(**ref), **rest)  # type: ignore[arg-type]  # checked there
    return RefusedItem(
        _kept(ref, "external_id", refused),
        _kept_path(ref, refused),
        _kept(ref, "source_revision", refused),
        _kept(fields, "collection_id", refused),
        tuple(sorted(set(refused))),
    )


def _discovery(discovery: Discovery) -> CheckedDiscovery:
    collections = [
        _collection_entry(c)
        for c in _each(discovery.collections, DiscoveredCollection, "collections")
    ]
    valid_collections = tuple(c for c in collections if type(c) is DiscoveredCollection)
    known = frozenset(c.external_id for c in valid_collections)
    refused_ids = frozenset(
        c.external_id for c in collections if type(c) is RefusedCollection and c.external_id
    )
    items = [
        _item_entry(item, known, refused_ids)
        for item in _each(discovery.items, DiscoveredItem, "items")
    ]
    refused_items = tuple(item for item in items if type(item) is RefusedItem)
    ids = [item.ref.external_id for item in items if type(item) is DiscoveredItem]
    ids += [item.external_id for item in refused_items if item.external_id is not None]
    if len(ids) != len(set(ids)):
        raise InvalidValue("an item is discovered twice")
    partial = _field_values(discovery, Discovery)["partial"]
    valid = tuple(i for i in items if type(i) is DiscoveredItem)
    return CheckedDiscovery(
        Discovery(valid_collections, valid, partial=partial),  # type: ignore[arg-type]
        refused_items,
        tuple(c for c in collections if type(c) is RefusedCollection),
    )


def _fetched(item: FetchedItem) -> FetchedItem:
    # The content hash is computed again by the constructor, never copied.
    return _built(item, FetchedItem, ref=_ref)


def _same_hash(given: FetchedItem, rebuilt: FetchedItem) -> bool:
    supplied = given.content_hash
    return type(supplied) is str and supplied == rebuilt.content_hash


def _evidence(result: PermissionEvidence) -> PermissionEvidence:
    return PermissionEvidence(result.principals, result.read_at)


def change_batch(batch: ChangeBatch) -> CheckedBatch:
    """The batch's checkpoint and every :class:`Change` built again, each entry checked on its
    own: one refused entry is reported, never the whole batch (a refused checkpoint is)."""
    return _rebuilt(lambda: _change_batch(batch), "changes returned an invalid batch")


def discovery(result: Discovery) -> CheckedDiscovery:
    """Every collection, item and item ref built again, each entry checked on its own."""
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
