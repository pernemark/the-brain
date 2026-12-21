"""The content store port: content-addressed blobs (spec D1, D6, D7; ADR 0001).

A blob is identified by the lower-case hex SHA-256 of its bytes, so a revision's blob never
changes. Implementations: ``brain.core.s3_content_store`` (S3 API) and
``brain.testing.fake_content_store`` (memory). Both keep the ``content_objects`` ledger in step
(``brain.core.content_ledger``) and satisfy one contract test.

The content store is core-internal. It is not part of ``brain.core.connector_api``, and it decides
nothing about who may see a blob: a caller asks ``brain.permissions`` first (ADR 0003).

Every error message is fixed text. None carries a key, a credential, an endpoint or content.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Protocol

HASH_PATTERN = re.compile(r"[0-9a-f]{64}")
# Printable ASCII, no leading or trailing space: `type/subtype` with optional parameters.
_MEDIA_TYPE = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?")
MAX_MEDIA_TYPE_LENGTH = 255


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
    """Return ``media_type`` if it is a plausible media type, else raise ``ValueError``."""
    if (
        not isinstance(media_type, str)
        or len(media_type) > MAX_MEDIA_TYPE_LENGTH
        or _MEDIA_TYPE.fullmatch(media_type) is None
        or "/" not in media_type
    ):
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


class ContentStore(Protocol):
    """Content-addressed blob storage.

    ``put`` of the same bytes again stores nothing new and returns an equal ``BlobRef``. ``get``
    raises ``BlobNotFound`` for a missing blob and ``ContentIntegrityError`` when what it read does
    not hash to the key. Every method raises ``ValueError`` for a hash that is not 64 lower-case hex
    digits before it makes any request. ``delete`` of a missing blob does nothing. Whether anything
    calls ``delete`` is a retention decision of the owner (spec D13), not made here.
    """

    async def put(self, data: bytes, media_type: str) -> BlobRef: ...

    async def get(self, content_hash: str) -> bytes: ...

    async def exists(self, content_hash: str) -> bool: ...

    async def delete(self, content_hash: str) -> None: ...
