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

import asyncio
from collections.abc import Callable, Iterator
from time import monotonic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

from brain.core import connector_text, guard_exceptions, text_policy
from brain.core.connector_errors import ContractViolation, InvalidValue, RateLimited
from brain.core.connector_evidence import PermissionEvidence
from brain.core.connector_fields import as_tuple, history_pairs
from brain.core.connector_rebuild_entries import (
    change_entry,
    collection_entry,
    field_values,
    item_entry,
)
from brain.core.connector_refusals import (
    CheckedBatch,
    CheckedDiscovery,
    RefusedCollection,
    RefusedItem,
)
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

TURN_SECONDS = 0.05  # how long the check of a listing goes on before it gives the loop a turn
FORGED_HASH = "fetch returned a content hash that is not the content's"


def _each[T](values: object, item_type: type[T], what: str) -> tuple[T, ...]:
    """``values`` as a tuple whose members are exactly ``item_type``, else :class:`InvalidValue`."""
    return as_tuple(values, item_type, what)  # type: ignore[return-value]  # types checked there


def _built[T: DataclassInstance](
    value: object, cls: type[T], **nested: Callable[[object], object]
) -> T:
    """A new ``cls`` from ``value``'s fields; each field named in ``nested`` built again by it.

    Every text field of ``cls`` passes the one predicate first (``brain.core.connector_text``), or
    the whole value is :class:`InvalidValue`: used where one bad field refuses the whole result
    (a fetched item, its ref, a checkpoint). Entries of a batch or a discovery are checked one by
    one instead (:mod:`brain.core.connector_rebuild_entries`).
    """
    fields = field_values(value, cls)
    if connector_text.refused(fields, cls):
        raise InvalidValue("a value holds text the core does not accept")
    for name, build in nested.items():
        fields[name] = build(fields[name])
    return cls(**fields)


def _ref(ref: object) -> ItemRef:
    return _built(ref, ItemRef)


def guarded[T](build: Callable[[], T], message: str) -> T:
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


def _change_batch(batch: ChangeBatch) -> CheckedBatch:
    """The checkpoint first (a refused one refuses the whole batch), then each entry."""
    changes = _each(batch.changes, Change, "changes")
    checkpoint = _built(batch.next_checkpoint, Checkpoint)
    entries = tuple(
        change_entry(change, position, checkpoint.value) for position, change in enumerate(changes)
    )
    valid = tuple(entry for entry in entries if type(entry) is Change)
    fields = field_values(batch, ChangeBatch)  # never the class default
    histories = history_pairs(fields["histories"])
    if not all(text_policy.text_ok(t, text_policy.MAX_KEY_BYTES) for p in histories for t in p):
        raise InvalidValue("a history is not text the core accepts")
    rebuilt = ChangeBatch(
        valid,
        checkpoint,
        batch.complete,
        partial=fields["partial"],  # type: ignore[arg-type]
        histories=histories,
    )
    return CheckedBatch(rebuilt, entries)


def next_turn() -> float:
    """When the event loop is due its next turn, counted from now."""
    return monotonic() + TURN_SECONDS


def turn_is_due(at: float) -> bool:
    return monotonic() >= at


async def in_turns[T](steps: Iterator[T | None], message: str) -> T:
    """What ``steps`` gives in the end, with a turn of the event loop wherever it gives None.

    Each piece of work between two turns runs inside the guard (:func:`guarded`, with ``message``),
    and the turn outside it, so a cancellation that arrives there ends the check as a cancellation.
    """
    result: T | None = None
    while result is None:
        result = guarded(lambda: next(steps), message)
        if result is None:
            await asyncio.sleep(0)
    return result


def _discovery(discovery: Discovery) -> Iterator[CheckedDiscovery | None]:
    """None wherever the event loop is due a turn, then the checked listing, once.

    What the listing holds is taken before the first turn: the two lists and ``partial``. Its values
    are read one by one, each once and in one go (``brain.core.connector_rebuild_entries``).
    """
    due = next_turn()
    given_collections = _each(discovery.collections, DiscoveredCollection, "collections")
    given_items = _each(discovery.items, DiscoveredItem, "items")
    partial = field_values(discovery, Discovery)["partial"]  # never the class default
    collections: list[DiscoveredCollection | RefusedCollection] = []
    for collection in given_collections:
        if turn_is_due(due):
            yield None
            due = next_turn()  # what others did in the turn is no work of this check
        collections.append(collection_entry(collection))
    valid_collections = tuple(c for c in collections if type(c) is DiscoveredCollection)
    known = frozenset(c.external_id for c in valid_collections)
    refused_ids = frozenset(
        c.external_id for c in collections if type(c) is RefusedCollection and c.external_id
    )
    items: list[DiscoveredItem | RefusedItem] = []
    for item in given_items:
        if turn_is_due(due):
            yield None
            due = next_turn()
        items.append(item_entry(item, known, refused_ids))
    refused_items = tuple(item for item in items if type(item) is RefusedItem)
    ids = [item.ref.external_id for item in items if type(item) is DiscoveredItem]
    ids += [item.external_id for item in refused_items if item.external_id is not None]
    if len(ids) != len(set(ids)):
        raise InvalidValue("an item is discovered twice")
    valid = tuple(i for i in items if type(i) is DiscoveredItem)
    yield CheckedDiscovery(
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
    fields = field_values(result, PermissionEvidence)  # every field, never a class default
    return PermissionEvidence(**fields)  # type: ignore[arg-type]  # the constructor checks them


def change_batch(batch: ChangeBatch) -> CheckedBatch:
    """The batch's checkpoint and every :class:`Change` built again, each entry checked on its
    own: one refused entry is reported, never the whole batch (a refused checkpoint is)."""
    return guarded(lambda: _change_batch(batch), "changes returned an invalid batch")


async def discovery(result: Discovery) -> CheckedDiscovery:
    """Every collection, item and item ref built again, each entry checked on its own.

    A listing can be as long as its source, so between two entries the event loop gets a turn as
    soon as :data:`TURN_SECONDS` have gone: heartbeats and other jobs go on
    (``docs/work/M12-69.md``; :func:`in_turns`). Nothing is handed on before the last entry is
    checked.

    A connector must not alter a value after returning it. One that does so in a turn gets nothing
    past a rule, but the lists are of one moment and the values in them are not, so the listing can
    be a mixture of before and after.
    """
    return await in_turns(_discovery(result), "discover returned an invalid discovery")


def fetched(item: FetchedItem) -> FetchedItem:
    """A new item, its ref built again and its content hash recomputed; the hash the connector's
    item carries must be exactly that one."""
    rebuilt = guarded(lambda: _fetched(item), "fetch returned an invalid item")
    if not guarded(lambda: _same_hash(item, rebuilt), FORGED_HASH):
        raise ContractViolation(FORGED_HASH) from None
    return rebuilt


def _retry_after(error: RateLimited) -> object:
    """The number the connector's error holds, or None if reading it raises: a subclass may have
    made it a property, and an error that cannot be read is still a limit."""
    try:
        return error.retry_after
    except BaseException as raised:
        if guard_exceptions.propagates(raised, guard_exceptions.cancelling()):
            raise
    return None


def rate_limited(error: RateLimited) -> RateLimited:
    """A new error of exactly the core's class that holds only the connector's ``retry_after``,
    checked again (it may have been altered)."""
    return RateLimited(_retry_after(error))


def evidence(result: PermissionEvidence) -> PermissionEvidence:
    """New evidence: every principal parsed again from its string, ``read_at`` checked again."""
    return guarded(lambda: _evidence(result), "permissions returned invalid evidence")
