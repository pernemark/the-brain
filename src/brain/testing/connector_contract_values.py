"""Exact-type checks of what a connector returns, run before the kit compares anything.

The kit never trusts ``==``, ``!=``, ``in`` or ``hash`` on an object a connector made: a ``str``
subclass can override them and match every expected kind, status, id or collection. So every
value the kit compares is checked here to be exactly a ``str`` (or ``None`` where the field is
optional), exactly a ``bool``, or exactly the contract's own type, every sequence exactly a
``tuple``, and every time exactly a ``datetime`` with a stdlib ``tzinfo``. Written independently
of the value types' own validation, so a value altered after construction
(``object.__setattr__``) is caught too, and every field is read through
:func:`~brain.testing.connector_contract_failure.read`, so a deleted field
(``object.__delattr__``) or a read that raises is the named rule, never a bare error. A failure
is rule ``value-type``; its message names the field, never the value.

Rule ``text-value`` (:func:`batch_text`, :func:`discovery_text`, :func:`fetched_text`, run right
after the exact-type checks and before any comparison): every text field passes the core's one
predicate with the core's bounds (``brain.core.text_policy`` through the table of
``brain.core.connector_text``, the same the guard applies), and no ``change_key`` starts with the
reserved ``refused:``. So a connector learns of a dirty title in its own kit run, not in
production. The message names the field and the entry's external id if the scenario names it,
never the text.
"""

from __future__ import annotations

from brain.core import connector_text, text_policy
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
from brain.testing.connector_contract_failure import VALUE_TYPE, ContractFailure, read

RULE = VALUE_TYPE
TEXT_VALUE = "text-value"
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


def _texts(value: object, names: tuple[str, ...], what: str) -> None:
    """Each field in ``names`` is present and exactly a ``str``."""
    for name in names:
        _text(read(value, name, f"{what}.{name}"), f"{what}.{name}")


def _optional_texts(value: object, names: tuple[str, ...], what: str) -> None:
    """Each field in ``names`` is present and exactly a ``str`` or ``None``."""
    for name in names:
        _optional_text(read(value, name, f"{what}.{name}"), f"{what}.{name}")


def ref(value: object, what: str = "ref") -> ItemRef:
    if type(value) is not ItemRef:
        raise _fail(what)
    _texts(value, ("external_id",), what)
    _optional_texts(value, ("path", "source_revision"), what)
    return value


def change_batch(batch: object) -> tuple[tuple[Change, ...], Checkpoint, bool]:
    """The batch's changes, checkpoint and flag, each of exactly its contract type."""
    if type(batch) is not ChangeBatch:
        raise _fail("the result of changes")
    changes = _tuple_of(read(batch, "changes", "changes"), Change, "changes")
    for change in changes:
        _one_of(read(change, "kind", "a change kind"), CHANGE_KINDS, "a change kind")
        _texts(change, ("external_id", "change_key"), "a change")
        _optional_texts(change, ("path", "source_revision", "title", "collection_id"), "a change")
    checkpoint = read(batch, "next_checkpoint", "next_checkpoint")
    if type(checkpoint) is not Checkpoint:
        raise _fail("next_checkpoint")
    _texts(checkpoint, ("value",), "next_checkpoint")
    complete = read(batch, "complete", "complete")
    if type(complete) is not bool:
        raise _fail("complete")
    _partial(batch)
    histories(batch)
    return changes, checkpoint, complete


def histories(batch: object) -> tuple[tuple[str, str], ...]:
    """The batch's histories, each a pair of exactly ``str`` the core accepts, one per
    collection."""
    found = _tuple_of(read(batch, "histories", "histories"), tuple, "histories")
    for pair in found:
        if len(pair) != 2 or any(type(part) is not str for part in pair):
            raise _fail("a history")
        if not all(text_policy.text_ok(part, text_policy.MAX_KEY_BYTES) for part in pair):
            raise ContractFailure(TEXT_VALUE, "a history is not text the core accepts")
        if not all(part.strip() for part in pair):
            raise ContractFailure(TEXT_VALUE, "a history is blank")
    if len({collection for collection, _ in found}) != len(found):
        raise ContractFailure(RULE, "a collection has two histories")
    return found


def _partial(value: object) -> None:
    if type(read(value, "partial", "partial")) is not bool:
        raise _fail("partial")


def discovery(result: Discovery) -> None:
    """Every collection and item of exactly its contract type, with exact text fields."""
    _partial(result)
    collections = read(result, "collections", "collections")
    for collection in _tuple_of(collections, DiscoveredCollection, "collections"):
        _texts(collection, ("external_id", "name"), "a collection")
        _optional_texts(collection, ("history",), "a collection")
    for item in _tuple_of(read(result, "items", "items"), DiscoveredItem, "items"):
        ref(read(item, "ref", "a discovered item ref"), "a discovered item ref")
        _optional_texts(item, ("collection_id", "reason", "canonical_url"), "a discovered item")
        status = read(item, "status", "a discovery status")
        _one_of(status, DISCOVERY_STATUSES, "a discovery status")


def fetched(item: FetchedItem) -> None:
    """Every field of a fetched item is present and of exactly its contract type.

    ``ref`` an exact :class:`ItemRef`; ``source_revision``, ``content_hash``, ``media_type``,
    ``path``, ``title`` and ``canonical_url`` exactly ``str``; ``owner`` exactly ``str`` or
    ``None``; ``fetched_at`` exactly a ``datetime`` whose ``tzinfo``
    :func:`brain.core.utc_times.to_utc` accepts. ``content`` must be present; its type is rule
    ``content-hash``.
    """
    ref(read(item, "ref", "ref"))
    _texts(
        item,
        ("source_revision", "content_hash", "media_type", "path", "title", "canonical_url"),
        "the fetched item",
    )
    _optional_texts(item, ("owner",), "the fetched item")
    read(item, "content", "the fetched item.content")
    if to_utc(read(item, "fetched_at", "fetched_at")) is None:
        raise _fail("fetched_at")


def _label(external_id: object, named: frozenset[str]) -> str:
    """The entry's id quoted if it is text the core accepts and the scenario names it."""
    if text_policy.text_ok(external_id, text_policy.MAX_KEY_BYTES) and external_id in named:
        return repr(external_id)
    return "an item the scenario does not name"


def _text_fields(value: object, cls: type, what: str, entry: object, named: frozenset[str]) -> None:
    """Rule ``text-value`` on the text fields of ``value`` (exactly ``cls``, already checked)."""
    fields = {
        name: read(value, name, f"{what}.{name}") for name, _, _ in connector_text.TEXT_FIELDS[cls]
    }
    refused = connector_text.refused(fields, cls)
    if refused:
        raise ContractFailure(
            TEXT_VALUE,
            f"{what}.{refused[0]} of {_label(entry, named)} is not text the core accepts",
        )


def batch_text(
    changes: tuple[Change, ...], checkpoint: Checkpoint, named: frozenset[str] = frozenset()
) -> None:
    """Rule ``text-value`` on a batch whose types :func:`change_batch` checked."""
    _text_fields(checkpoint, Checkpoint, "next_checkpoint", None, named)
    for change in changes:
        _text_fields(change, Change, "a change", read(change, "external_id", "a change"), named)


def discovery_text(result: Discovery, named: frozenset[str] = frozenset()) -> None:
    """Rule ``text-value`` on a discovery whose types :func:`discovery` checked."""
    collections = read(result, "collections", "collections")
    for collection in _tuple_of(collections, DiscoveredCollection, "collections"):
        entry = read(collection, "external_id", "a collection")
        _text_fields(collection, DiscoveredCollection, "a collection", entry, named)
    for item in _tuple_of(read(result, "items", "items"), DiscoveredItem, "items"):
        item_ref = read(item, "ref", "a discovered item ref")
        entry = read(item_ref, "external_id", "a discovered item ref")
        _text_fields(item_ref, ItemRef, "a discovered item ref", entry, named)
        _text_fields(item, DiscoveredItem, "a discovered item", entry, named)


def fetched_text(item: FetchedItem, named: frozenset[str] = frozenset()) -> None:
    """Rule ``text-value`` on a fetched item whose types :func:`fetched` checked."""
    item_ref = read(item, "ref", "ref")
    entry = read(item_ref, "external_id", "ref")
    _text_fields(item_ref, ItemRef, "the fetched item ref", entry, named)
    _text_fields(item, FetchedItem, "the fetched item", entry, named)
