"""Exact-type checks of what a connector returns, run before the kit compares anything.

The kit never trusts ``==``, ``!=``, ``in`` or ``hash`` on an object a connector made: a ``str``
subclass can override them and match every expected kind, status, id or collection. So every
value the kit compares is checked here to be exactly a ``str`` (or ``None`` where the field is
optional), exactly a ``bool``, or exactly the contract's own type, every sequence exactly a
``tuple``, and every time exactly a ``datetime`` with a stdlib ``tzinfo``. Written independently
of the value types' own validation, so a value altered after construction
(``object.__setattr__``) is caught too. A failure is rule ``value-type``; its message
names the field, never the value.
"""

from __future__ import annotations

from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    ItemRef,
)
from brain.core.utc_times import to_utc
from brain.testing.connector_contract_evidence import ContractFailure

RULE = "value-type"
CHANGE_KINDS = ("added", "changed", "renamed", "deleted")
DISCOVERY_STATUSES = ("available", "skipped")


def _fail(what: str) -> ContractFailure:
    return ContractFailure(RULE, f"{what} is not of its exact contract type")


def _text(value: object, what: str) -> str:
    if type(value) is not str:
        raise _fail(what)
    return value


def _optional_text(value: object, what: str) -> None:
    if value is not None and type(value) is not str:
        raise _fail(what)


def _one_of(value: object, allowed: tuple[str, ...], what: str) -> None:
    if _text(value, what) not in allowed:
        raise ContractFailure(RULE, f"{what} is not one the contract knows")


def _tuple_of[T](values: object, item_type: type[T], what: str) -> tuple[T, ...]:
    if type(values) is not tuple:
        raise _fail(what)
    for value in values:
        if type(value) is not item_type:
            raise _fail(f"a member of {what}")
    return values


def ref(value: object, what: str = "ref") -> ItemRef:
    if type(value) is not ItemRef:
        raise _fail(what)
    _text(value.external_id, f"{what}.external_id")
    _optional_text(value.path, f"{what}.path")
    _optional_text(value.source_revision, f"{what}.source_revision")
    return value


def change_batch(batch: object) -> tuple[tuple[Change, ...], Checkpoint, bool]:
    """The batch's changes, checkpoint and flag, each of exactly its contract type."""
    if type(batch) is not ChangeBatch:
        raise _fail("the result of changes")
    changes = _tuple_of(batch.changes, Change, "changes")
    for change in changes:
        _one_of(change.kind, CHANGE_KINDS, "a change kind")
        _text(change.external_id, "a change external_id")
        _text(change.change_key, "a change key")
        for value, what in (
            (change.path, "a change path"),
            (change.source_revision, "a change source_revision"),
            (change.title, "a change title"),
            (change.collection_id, "a change collection_id"),
        ):
            _optional_text(value, what)
    checkpoint = batch.next_checkpoint
    if type(checkpoint) is not Checkpoint:
        raise _fail("next_checkpoint")
    _text(checkpoint.value, "next_checkpoint.value")
    if type(batch.complete) is not bool:
        raise _fail("complete")
    return changes, checkpoint, batch.complete


def discovery(result: Discovery) -> None:
    """Every collection and item of exactly its contract type, with exact text fields."""
    for collection in _tuple_of(result.collections, DiscoveredCollection, "collections"):
        _text(collection.external_id, "a collection external_id")
        _text(collection.name, "a collection name")
    for item in _tuple_of(result.items, DiscoveredItem, "items"):
        ref(item.ref, "a discovered item ref")
        _optional_text(item.collection_id, "a discovered item collection_id")
        _one_of(item.status, DISCOVERY_STATUSES, "a discovery status")
        _optional_text(item.reason, "a discovery reason")


def fetched(item: FetchedItem) -> None:
    """The ref, revision and content hash of a fetched item are exactly ``str``."""
    ref(item.ref)
    _text(item.source_revision, "source_revision")
    _text(item.content_hash, "content_hash")
    _text(item.media_type, "media_type")
    _text(item.path, "path")
    if to_utc(item.fetched_at) is None:
        raise _fail("fetched_at")
