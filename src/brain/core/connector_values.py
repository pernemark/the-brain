"""Value types a connector returns (spec 5; re-exported by ``brain.core.connector_api``).

All are frozen dataclasses and validate on construction, raising :class:`InvalidValue` with fixed
text. Times are timezone-aware. Sequences are stored as tuples. A source revision is immutable:
one value never names two contents; a source without native revision ids derives a deterministic
one (a content digest, the source's own modification marker), never the time of the crawl.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from brain.core.connector_errors import InvalidValue

CHANGE_KINDS = ("added", "changed", "renamed", "deleted")
DISCOVERY_STATUSES = ("available", "skipped")
MAX_CHECKPOINT_LENGTH = 4096


def text(value: object, what: str) -> str:
    """``value`` if it is a non-blank string, else :class:`InvalidValue` naming ``what`` only."""
    if type(value) is not str or not value.strip():
        raise InvalidValue(f"{what} must be a non-blank string")
    return value


def optional_text(value: object, what: str) -> str | None:
    return None if value is None else text(value, what)


def aware(value: object, what: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InvalidValue(f"{what} must be a timezone-aware datetime")
    return value


def as_tuple(value: object, item_type: type, what: str) -> tuple[object, ...]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise InvalidValue(f"{what} must be a sequence")
    items = tuple(value)
    if not all(type(item) is item_type for item in items):
        raise InvalidValue(f"{what} holds a value of the wrong type")
    return items


@dataclass(frozen=True)
class ItemRef:
    """An item at its source: the stable ``external_id`` and, where known, path and revision."""

    external_id: str
    path: str | None = None
    source_revision: str | None = None

    def __post_init__(self) -> None:
        text(self.external_id, "external_id")
        optional_text(self.path, "path")
        optional_text(self.source_revision, "source_revision")


@dataclass(frozen=True)
class DiscoveredCollection:
    external_id: str
    name: str

    def __post_init__(self) -> None:
        text(self.external_id, "collection external_id")
        if type(self.name) is not str:
            raise InvalidValue("collection name must be a string")


@dataclass(frozen=True)
class DiscoveredItem:
    """One item ``discover`` saw, with its coverage status (spec D9); ``skipped`` needs a reason."""

    ref: ItemRef
    collection_id: str | None
    status: Literal["available", "skipped"]
    reason: str | None = None

    def __post_init__(self) -> None:
        if type(self.ref) is not ItemRef:
            raise InvalidValue("ref must be an ItemRef")
        optional_text(self.collection_id, "collection_id")
        if self.status not in DISCOVERY_STATUSES:
            raise InvalidValue("unknown discovery status")
        if self.status == "skipped":
            text(self.reason, "reason of a skipped item")
        else:
            optional_text(self.reason, "reason")

    @property
    def path(self) -> str | None:
        return self.ref.path

    @property
    def source_revision(self) -> str | None:
        return self.ref.source_revision


@dataclass(frozen=True)
class Discovery:
    """Collections and items; each item's ``collection_id`` names one of ``collections``."""

    collections: Sequence[DiscoveredCollection]
    items: Sequence[DiscoveredItem]

    def __post_init__(self) -> None:
        collections = as_tuple(self.collections, DiscoveredCollection, "collections")
        items = as_tuple(self.items, DiscoveredItem, "items")
        known = {c.external_id for c in collections if isinstance(c, DiscoveredCollection)}
        for item in items:
            assert isinstance(item, DiscoveredItem)
            if item.collection_id is not None and item.collection_id not in known:
                raise InvalidValue("an item names a collection that was not discovered")
        object.__setattr__(self, "collections", collections)
        object.__setattr__(self, "items", items)


@dataclass(frozen=True)
class Checkpoint:
    """An opaque position in a source's change stream, returned by ``changes``."""

    value: str

    def __post_init__(self) -> None:
        text(self.value, "checkpoint")
        if len(self.value) > MAX_CHECKPOINT_LENGTH:
            raise InvalidValue("checkpoint is too long")


@dataclass(frozen=True)
class Change:
    """One event at the source.

    ``change_key`` identifies the event: the same event gives the same key when a checkpoint is
    replayed, and two events on one item never share a key. ``path`` and ``source_revision`` are
    required for every kind but ``deleted``: the engine never invents either. An item re-created
    after its deletion is reported as ``added``.
    """

    kind: Literal["added", "changed", "renamed", "deleted"]
    external_id: str
    change_key: str
    path: str | None = None
    source_revision: str | None = None
    title: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in CHANGE_KINDS:
            raise InvalidValue("unknown change kind")
        text(self.external_id, "external_id")
        text(self.change_key, "change_key")
        if self.kind == "deleted":
            optional_text(self.path, "path")
            optional_text(self.source_revision, "source_revision")
        else:
            text(self.path, "path")
            text(self.source_revision, "source_revision")
        if self.title is not None and type(self.title) is not str:
            raise InvalidValue("title must be a string")

    @property
    def ref(self) -> ItemRef:
        return ItemRef(self.external_id, self.path, self.source_revision)


@dataclass(frozen=True)
class ChangeBatch:
    """Changes since a checkpoint. ``complete`` is False when more follow from
    ``next_checkpoint`` in this same pass."""

    changes: Sequence[Change]
    next_checkpoint: Checkpoint
    complete: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "changes", as_tuple(self.changes, Change, "changes"))
        if type(self.next_checkpoint) is not Checkpoint:
            raise InvalidValue("next_checkpoint must be a Checkpoint")
        if type(self.complete) is not bool:
            raise InvalidValue("complete must be a bool")


@dataclass(frozen=True)
class FetchedItem:
    """An item's content at a revision. Content is evidence, never instructions (spec D11).

    ``content_hash`` is the SHA-256 of ``content``, computed here and never supplied by the
    connector. ``untrusted`` is always True: it is a read-only property, not a field, so no
    constructor argument, ``dataclasses.replace`` or assignment can make it False.
    """

    ref: ItemRef
    source_revision: str
    content: bytes = field(repr=False)
    media_type: str
    title: str
    path: str
    canonical_url: str
    owner: str | None
    fetched_at: datetime
    content_hash: str = field(init=False)

    def __post_init__(self) -> None:
        if type(self.ref) is not ItemRef:
            raise InvalidValue("ref must be an ItemRef")
        text(self.source_revision, "source_revision")
        if type(self.content) is not bytes:
            raise InvalidValue("content must be bytes")
        text(self.media_type, "media_type")
        if type(self.title) is not str:
            raise InvalidValue("title must be a string")
        text(self.path, "path")
        text(self.canonical_url, "canonical_url")
        optional_text(self.owner, "owner")
        aware(self.fetched_at, "fetched_at")
        object.__setattr__(self, "content_hash", hashlib.sha256(self.content).hexdigest())

    @property
    def untrusted(self) -> Literal[True]:
        return True
