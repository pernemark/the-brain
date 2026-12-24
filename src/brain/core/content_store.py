"""The content store port: content-addressed blobs (spec D1, D6, D7; ADR 0001).

A blob is identified by the lower-case hex SHA-256 of its bytes, so a revision's blob never
changes. Implementations: ``brain.core.s3_content_store`` (S3 API) and
``brain.testing.fake_content_store`` (memory). Both keep the ``content_objects`` ledger in step
(``brain.core.content_ledger``) and satisfy one contract test.

The content store is core-internal. It is not part of ``brain.core.connector_api``, and it decides
nothing about who may see a blob: a caller asks ``brain.permissions`` first (ADR 0003).

Every error message is fixed text. None carries a key, a credential, an endpoint or content.

A ``put`` and the purge's ``delete`` of the same bytes may run at once, so ``put`` takes these
steps, in this order (``docs/work/M12-6.md`` decision 9):

1. set the ledger row's ``stored_at`` to now, if there is a row, and commit;
2. write the object;
3. insert the row, or set ``stored_at`` again.

``brain.core.content_purge`` deletes only a blob whose row is old, under that row's lock. A ``put``
that comes first makes the row young; one that comes later waits at step 1 until the delete has
committed, then writes the object again. A first ``put`` adds its row only after the object, so a
row never stands for an object that was not written yet.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Protocol

import psycopg

from brain.core.media_types import is_media_type

HASH_PATTERN = re.compile(r"[0-9a-f]{64}")


class ContentStoreError(Exception):
    """Base of every content store failure."""


class BlobNotFound(ContentStoreError):
    """No blob has this hash."""

    def __init__(self) -> None:
        super().__init__("blob not found")


class ContentIntegrityError(ContentStoreError):
    """The bytes read back do not hash to the key they were stored under."""

    def __init__(self) -> None:
        super().__init__("stored content does not match its hash")


class ContentStoreUnavailable(ContentStoreError):
    """The store could not be reached, refused the request or answered unusably."""

    def __init__(self) -> None:
        super().__init__("content store unavailable")


def validate_hash(content_hash: object) -> str:
    """Return ``content_hash`` if it is 64 lower-case hex digits, else raise ``ValueError``.

    ``fullmatch``, not ``match`` with ``$``: a trailing newline is not accepted. The message never
    repeats the value.
    """
    if not isinstance(content_hash, str) or HASH_PATTERN.fullmatch(content_hash) is None:
        raise ValueError("content hash must be 64 lower-case hex digits")
    return content_hash


def validate_media_type(media_type: object) -> str:
    """Return ``media_type`` if :func:`brain.core.media_types.is_media_type` accepts it, else raise
    ``ValueError``. The same function checks ``FetchedItem.media_type``, so the two never drift."""
    if not is_media_type(media_type):
        raise ValueError("media type must be printable ASCII of the form type/subtype")
    return media_type


def object_key(content_hash: str) -> str:
    """The object key ``sha256/<aa>/<hash>``, built only from a validated hash."""
    validate_hash(content_hash)
    return f"sha256/{content_hash[:2]}/{content_hash}"


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class BlobRef:
    """Names a stored blob. ``content_hash`` is the lower-case hex SHA-256 of its ``size`` bytes."""

    content_hash: str
    size: int
    media_type: str

    def __post_init__(self) -> None:
        validate_hash(self.content_hash)
        validate_media_type(self.media_type)
        if type(self.size) is not int or self.size < 0:
            raise ValueError("blob size must be a non-negative integer")


def blob_ref(data: bytes, media_type: str) -> BlobRef:
    """The reference for ``data``: its hash is computed here, never supplied by a caller."""
    if not isinstance(data, bytes):
        raise TypeError("content must be bytes")
    return BlobRef(hash_bytes(data), len(data), media_type)


# Every key that `object_key` makes begins with this, and a listing asks for nothing else.
KEY_PREFIX = "sha256/"


@dataclass(frozen=True, slots=True)
class StoredBlob:
    """One object of a listing: the hash its key names, and its size."""

    content_hash: str
    size: int


@dataclass(frozen=True, slots=True)
class StoredPage:
    """A page of :meth:`ContentStore.stored`. Fewer blobs than the limit: the listing has ended.

    ``foreign`` counts the keys under ``sha256/`` that are not the key of a hash, between
    ``after`` and the page's last blob, or the end of the listing when the page is short."""

    blobs: tuple[StoredBlob, ...]
    foreign: int


class PageBuilder:
    """Makes one :class:`StoredPage` of keys in key order, for every ``ContentStore``.

    A hash that does not ascend, or a size that is none, is an unusable answer: a listing in another
    order would make objects look missing."""

    def __init__(self, after: str, limit: int) -> None:
        if limit < 1:
            raise ValueError("the limit of a page must be positive")
        # The listing starts behind this key; "" is the beginning.
        self.start_after = object_key(after) if after else ""
        self._last = after
        self._limit = limit
        self._blobs: list[StoredBlob] = []
        self._foreign = 0

    def add(self, key: str, size: object) -> bool:
        """Take the next key of the listing; whether the page is full."""
        if not key.startswith(KEY_PREFIX):
            return False
        content_hash = key.rsplit("/", 1)[-1]
        if HASH_PATTERN.fullmatch(content_hash) is None or key != object_key(content_hash):
            self._foreign += 1
            return False
        if content_hash <= self._last or not isinstance(size, int) or size < 0:
            raise ContentStoreUnavailable
        self._last = content_hash
        self._blobs.append(StoredBlob(content_hash, size))
        return len(self._blobs) == self._limit

    def page(self) -> StoredPage:
        return StoredPage(tuple(self._blobs), self._foreign)


class ContentStore(Protocol):
    """Content-addressed blob storage.

    ``put`` of the same bytes again stores nothing new and returns an equal ``BlobRef``. ``get``
    raises ``BlobNotFound`` for a missing blob and ``ContentIntegrityError`` when what it read does
    not hash to the key. Every method raises ``ValueError`` for a hash that is not 64 lower-case hex
    digits before it makes any request.

    ``delete`` removes the object, then its ledger row, on ``conn`` when the caller gives one: a
    caller that holds the row's lock would wait for itself on another connection. ``conn``'s
    transaction is the caller's to end. ``delete`` of a missing blob does nothing. It sends exactly
    one request to the store, and returns, or raises, only once that request has ended, also when it
    is cancelled: a request sent again could leave the first to land later. It does not
    look for references: only ``brain.core.content_purge`` calls it, under the owner's retention
    policy (spec D13).

    ``stored`` lists what the store holds: the next ``limit`` blobs in the order of their hashes,
    after the hash ``after`` ("" for the first page). It raises ``ContentStoreUnavailable`` when the
    store's answer failed or was cut: a page is never silently incomplete.
    """

    async def put(self, data: bytes, media_type: str) -> BlobRef: ...

    async def get(self, content_hash: str) -> bytes: ...

    async def exists(self, content_hash: str) -> bool: ...

    async def stored(self, after: str, limit: int) -> StoredPage: ...

    async def delete(
        self, content_hash: str, conn: psycopg.AsyncConnection[Any] | None = None
    ) -> None: ...
