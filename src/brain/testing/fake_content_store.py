"""An in-memory ``ContentStore`` for tests (spec D7), with the same ledger rows as the S3 adapter.

It holds blobs in a dict keyed by the same ``sha256/<aa>/<hash>`` object key and follows the
contract in ``brain.core.content_store``; ``tests/core/test_content_store_contract.py`` runs the
same checks against it and against ``S3ContentStore``. ``keys`` and ``overwrite`` are test
backdoors (to count objects, and to damage one behind the store's back).
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.content_ledger import ConnectionProvider, forget, record, touch
from brain.core.content_store import (
    BlobNotFound,
    BlobRef,
    ContentIntegrityError,
    PageBuilder,
    StoredPage,
    blob_ref,
    hash_bytes,
    object_key,
    validate_hash,
)


class FakeContentStore:
    def __init__(self, connect: ConnectionProvider) -> None:
        self._objects: dict[str, bytes] = {}
        self._connect = connect

    def __repr__(self) -> str:
        return "<FakeContentStore>"

    async def put(self, data: bytes, media_type: str) -> BlobRef:
        ref = blob_ref(data, media_type)
        await touch(self._connect, ref.content_hash)
        await self._write(object_key(ref.content_hash), data)
        await record(self._connect, ref)
        return ref

    async def get(self, content_hash: str) -> bytes:
        data = self._objects.get(object_key(content_hash))
        if data is None:
            raise BlobNotFound
        if hash_bytes(data) != content_hash:
            raise ContentIntegrityError
        return data

    async def exists(self, content_hash: str) -> bool:
        return object_key(content_hash) in self._objects

    async def stored(self, after: str, limit: int) -> StoredPage:
        page = PageBuilder(after, limit)
        for key in sorted(self._objects):
            if key > page.start_after and page.add(key, len(self._objects[key])):
                break
        return page.page()

    async def delete(
        self, content_hash: str, conn: psycopg.AsyncConnection[Any] | None = None
    ) -> None:
        validate_hash(content_hash)
        await self._remove(object_key(content_hash))
        await forget(self._connect, content_hash, conn)

    async def _write(self, key: str, data: bytes) -> None:
        """The object request of ``put``: a test overrides it to stop there."""
        self._objects[key] = data

    async def _remove(self, key: str) -> None:
        """The object request of ``delete``: a test overrides it to stop there."""
        self._objects.pop(key, None)

    def keys(self, content_hash: str) -> list[str]:
        """Test backdoor: the object keys held for this hash (at most one)."""
        return sorted(key for key in self._objects if content_hash in key)

    def overwrite(self, content_hash: str, data: bytes) -> None:
        """Test backdoor: replace the bytes under a key without going through ``put``."""
        self._objects[object_key(content_hash)] = data
