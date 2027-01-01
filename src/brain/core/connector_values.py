"""Value types a connector returns (spec 5; re-exported by ``brain.core.connector_api``).

All are frozen dataclasses and validate on construction, raising :class:`InvalidValue` with fixed
text. Every text field is exactly a ``str`` and every flag exactly a ``bool``: a subclass could
override comparison and match any value. Times are timezone-aware. Sequences are stored as
tuples. A source revision is immutable: one value never names two contents; a source without
native revision ids derives a deterministic one (a content digest, the source's own modification
marker), never the time of the crawl.

Paths are relative and normalised, canonical links absolute ``http``/``https`` URLs
(``brain.core.connector_fields``); nothing here fetches anything.

Collections: ``Change.collection_id`` is the one carrier of an item's collection in a sync (the
engine creates the asset in that collection); ``FetchedItem`` does not repeat it. ``discover``
reports the collections and, for each item, the same id.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import KW_ONLY, dataclass, field
from datetime import datetime
from typing import Literal

from brain.core.connector_errors import InvalidValue
from brain.core.connector_fields import (
    as_tuple,
    aware,
    canonical_url,
    history_pairs,
    media_type,
    one_of,
    optional_path,
    optional_text,
    text,
)
from brain.core.connector_fields import path as relative_path

CHANGE_KINDS = ("added", "changed", "renamed", "deleted")
DISCOVERY_STATUSES = ("available", "skipped")
MAX_CHECKPOINT_LENGTH = 4096


@dataclass(frozen=True)
class ItemRef:
    """An item at its source: the stable ``external_id`` and, where known, path and revision."""

    external_id: str
    path: str | None = None
    source_revision: str | None = None

    def __post_init__(self) -> None:
        text(self.external_id, "external_id")
        optional_path(self.path)
        optional_text(self.source_revision, "source_revision")


@dataclass(frozen=True)
class DiscoveredCollection:
    external_id: str
    name: str
    # The name of the history that the links of this collection are in; None says nothing. The same
    # name means that everything a link captured under it names is still in the history; a name once
    # left never comes back (M12-106).
    history: str | None = field(default=None, repr=False, kw_only=True)

    def __post_init__(self) -> None:
        text(self.external_id, "collection external_id")
        optional_text(self.history, "history")
        if type(self.name) is not str:
            raise InvalidValue("collection name must be a string")


@dataclass(frozen=True)
class DiscoveredItem:
    """One item ``discover`` saw, with its coverage status (spec D9); ``skipped`` needs a reason.

    ``ref.path`` is required for every status: the engine creates an asset for a skipped item
    too and never invents a path. ``ref.source_revision`` stays optional (a source cannot always
    name a revision without reading the item).
    """

    ref: ItemRef
    collection_id: str | None
    status: Literal["available", "skipped"]
    reason: str | None = None
    # The canonical link of the item at this path and revision, as the source has it now; None says
    # nothing (M12-106).
    canonical_url: str | None = field(default=None, repr=False, kw_only=True)

    def __post_init__(self) -> None:
        if type(self.ref) is not ItemRef:
            raise InvalidValue("ref must be an ItemRef")
        relative_path(self.ref.path, "path of a discovered item")
        optional_text(self.collection_id, "collection_id")
        one_of(self.status, DISCOVERY_STATUSES, "discovery status")
        if self.status == "skipped":
            text(self.reason, "reason of a skipped item")
        else:
            optional_text(self.reason, "reason")
        if self.canonical_url is not None:
            canonical_url(self.canonical_url)

    @property
    def path(self) -> str | None:
        return self.ref.path

    @property
    def source_revision(self) -> str | None:
        return self.ref.source_revision


@dataclass(frozen=True)
class Discovery:
    """Collections and items; each item's ``collection_id`` names one of ``collections``, and no
    two items share an external id. ``partial`` is True when the connector knows that the pass did
    not observe the whole source. A connector that names a history for a collection does not leave
    part of it out and only say ``partial``, as the reconcile asked for then counts as done."""

    collections: Sequence[DiscoveredCollection]
    items: Sequence[DiscoveredItem]
    _: KW_ONLY
    partial: bool = False

    def __post_init__(self) -> None:
        collections = as_tuple(self.collections, DiscoveredCollection, "collections")
        items = as_tuple(self.items, DiscoveredItem, "items")
        known = {c.external_id for c in collections if isinstance(c, DiscoveredCollection)}
        seen: set[str] = set()
        for item in items:
            assert isinstance(item, DiscoveredItem)
            if item.collection_id is not None and item.collection_id not in known:
                raise InvalidValue("an item names a collection that was not discovered")
            if item.ref.external_id in seen:
                raise InvalidValue("an item is discovered twice")
            seen.add(item.ref.external_id)
        if type(self.partial) is not bool:
            raise InvalidValue("partial must be a bool")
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
    after its deletion is reported as ``added``. ``collection_id`` is the external id of a
    collection ``discover`` reports, None only where the source has no collections.
    """

    kind: Literal["added", "changed", "renamed", "deleted"]
    external_id: str
    change_key: str
    path: str | None = None
    source_revision: str | None = None
    title: str | None = None
    collection_id: str | None = None

    def __post_init__(self) -> None:
        one_of(self.kind, CHANGE_KINDS, "change kind")
        text(self.external_id, "external_id")
        text(self.change_key, "change_key")
        if self.kind == "deleted":
            optional_path(self.path)
            optional_text(self.source_revision, "source_revision")
        else:
            relative_path(self.path)
            text(self.source_revision, "source_revision")
        if self.title is not None and type(self.title) is not str:
            raise InvalidValue("title must be a string")
        optional_text(self.collection_id, "collection_id")

    @property
    def ref(self) -> ItemRef:
        return ItemRef(self.external_id, self.path, self.source_revision)


@dataclass(frozen=True)
class ChangeBatch:
    """Changes since a checkpoint. ``complete`` is False when more follow from
    ``next_checkpoint`` in this same pass. ``partial`` is True when the connector knows that the
    pass this batch belongs to did not observe the whole source (a budget, a refused or failed
    page); it deletes nothing and changes no catalog write."""

    changes: Sequence[Change]
    next_checkpoint: Checkpoint
    complete: bool
    _: KW_ONLY
    partial: bool = False
    # (collection external_id, history) for each collection whose entries may be fetched with a link
    # into a history, at most one each: ``DiscoveredCollection.history`` (M12-106).
    histories: Sequence[tuple[str, str]] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "changes", as_tuple(self.changes, Change, "changes"))
        object.__setattr__(self, "histories", history_pairs(self.histories))
        if type(self.next_checkpoint) is not Checkpoint:
            raise InvalidValue("next_checkpoint must be a Checkpoint")
        if type(self.complete) is not bool:
            raise InvalidValue("complete must be a bool")
        if type(self.partial) is not bool:
            raise InvalidValue("partial must be a bool")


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
        media_type(self.media_type)
        if type(self.title) is not str:
            raise InvalidValue("title must be a string")
        relative_path(self.path)
        canonical_url(self.canonical_url)
        optional_text(self.owner, "owner")
        # Stored as a new stdlib UTC datetime: the connector's tzinfo is never kept.
        object.__setattr__(self, "fetched_at", aware(self.fetched_at, "fetched_at"))
        object.__setattr__(self, "content_hash", hashlib.sha256(self.content).hexdigest())

    @property
    def untrusted(self) -> Literal[True]:
        return True
