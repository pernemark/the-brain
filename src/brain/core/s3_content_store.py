"""The S3 content store adapter (ADR 0001: any S3-compatible store; the dev stack runs SeaweedFS).

The only module that imports the S3 client library. Settings are ``BRAIN_CONTENT_STORE_*``; the
credentials are the secret files ``content_store_access_key`` and ``content_store_secret_key``,
read through ``read_secret`` and handed to the client only. A failure raises
``ContentStoreUnavailable`` (fixed text, no cause chained): no endpoint, key or credential reaches
an exception message, a ``repr`` or a log line. The client library is blocking, so every call runs
in a worker thread.

Client settings: path-style addressing, and request and response checksums only when the operation
requires them; integrity is this module's own SHA-256 check on ``get``.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable
from typing import Any

import boto3
import psycopg
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.parsers import ResponseParserError

from brain.config import MissingSecret, Settings, read_secret
from brain.core.content_ledger import ConnectionProvider, forget, record, touch
from brain.core.content_store import (
    KEY_PREFIX,
    BlobNotFound,
    BlobRef,
    ContentIntegrityError,
    ContentStoreUnavailable,
    PageBuilder,
    StoredPage,
    blob_ref,
    hash_bytes,
    object_key,
    validate_hash,
)

ACCESS_KEY_SECRET = "content_store_access_key"
SECRET_KEY_SECRET = "content_store_secret_key"
CHECK_TIMEOUT_SECONDS = 3.0
_MISSING_CODES = frozenset({"404", "NoSuchKey", "NotFound"})
_NO_BUCKET_CODES = frozenset({"404", "NoSuchBucket", "NotFound"})
_QUIET_LOGGERS = ("boto3", "botocore", "urllib3", "s3transfer")


def _quiet_client_logs() -> None:
    """Keep the client library's debug output (request headers and bodies) out of the logs."""
    for name in _QUIET_LOGGERS:
        logger = logging.getLogger(name)
        if logger.level == logging.NOTSET or logger.level < logging.WARNING:
            logger.setLevel(logging.WARNING)


def _build_client(settings: Settings, *, requests: int, timeout: float) -> Any:
    """A client with credentials from the secret files; ``MissingSecret`` names the file only.

    ``requests``: how often one call may be sent, the first time included."""
    access_key = read_secret(ACCESS_KEY_SECRET, settings).get_secret_value()
    secret_key = read_secret(SECRET_KEY_SECRET, settings).get_secret_value()
    _quiet_client_logs()
    return boto3.client(
        "s3",
        endpoint_url=settings.content_store_endpoint,
        region_name=settings.content_store_region,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            retries={"total_max_attempts": requests, "mode": "standard"},
            connect_timeout=timeout,
            read_timeout=max(timeout, 10.0),
            user_agent_extra="brain",
        ),
    )


def _error_code(exc: ClientError) -> str:
    error = exc.response.get("Error", {})
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return str(error.get("Code") or status or "")


async def _in_thread[T](operation: Callable[[], T]) -> T:
    """Run a blocking client call off the event loop; a client failure becomes one fixed error."""
    try:
        return await asyncio.to_thread(operation)
    except (BotoCoreError, ClientError, ResponseParserError, OSError):
        raise ContentStoreUnavailable from None


async def _to_its_end(operation: Callable[[], object]) -> None:
    """``_in_thread``, but a cancelled caller waits for the thread before the cancellation goes on:
    the request can then not land after the caller's transaction has ended."""
    # A plain future, not a task: a loop that shuts down cancels its tasks, and this must not end.
    running = asyncio.get_running_loop().run_in_executor(None, operation)
    cancelled: asyncio.CancelledError | None = None
    while not running.done():
        try:
            await asyncio.wait({running})  # cancelling this wait leaves `running` alone
        except asyncio.CancelledError as error:
            cancelled = error
    failure = running.exception()  # retrieved also when the caller gets the cancellation
    if cancelled is not None:
        raise cancelled
    if isinstance(failure, (BotoCoreError, ClientError, OSError)):
        raise ContentStoreUnavailable from None
    if failure is not None:
        raise failure


class S3ContentStore:
    """A ``ContentStore`` on an S3-compatible bucket, with its ledger in PostgreSQL."""

    def __init__(self, settings: Settings, connect: ConnectionProvider) -> None:
        self._client = _build_client(settings, requests=4, timeout=5.0)
        # A delete sent again could succeed while its first request has yet to land (M12-29).
        self._delete_client = _build_client(settings, requests=1, timeout=5.0)
        self._bucket = settings.content_store_bucket
        self._region = settings.content_store_region
        self._connect = connect

    def __repr__(self) -> str:
        return "<S3ContentStore>"

    async def ensure_bucket(self) -> None:
        """Create the bucket when it does not exist (start-up, and the per-session test bucket)."""

        def run() -> None:
            try:
                self._client.head_bucket(Bucket=self._bucket)
                return
            except ClientError as exc:
                if _error_code(exc) not in _NO_BUCKET_CODES:
                    raise
            args: dict[str, Any] = {"Bucket": self._bucket}
            if self._region != "us-east-1":
                args["CreateBucketConfiguration"] = {"LocationConstraint": self._region}
            try:
                self._client.create_bucket(**args)
            except ClientError as exc:
                if _error_code(exc) not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                    raise

        await _in_thread(run)

    async def put(self, data: bytes, media_type: str) -> BlobRef:
        ref = blob_ref(data, media_type)
        key = object_key(ref.content_hash)
        await touch(self._connect, ref.content_hash)  # before the object: see `content_store`
        # Always written: the same key and the same bytes, so one object and no change, and a
        # damaged copy is replaced. The media type lives in the ledger, not in the object.
        await _in_thread(lambda: self._client.put_object(Bucket=self._bucket, Key=key, Body=data))
        await record(self._connect, ref)
        return ref

    async def get(self, content_hash: str) -> bytes:
        key = object_key(content_hash)

        def run() -> bytes | None:
            try:
                response = self._client.get_object(Bucket=self._bucket, Key=key)
                body: bytes = response["Body"].read()
            except ClientError as exc:
                if _error_code(exc) in _MISSING_CODES:
                    return None
                raise
            return body

        data = await _in_thread(run)
        if data is None:
            raise BlobNotFound
        if hash_bytes(data) != content_hash:
            raise ContentIntegrityError
        return data

    async def exists(self, content_hash: str) -> bool:
        key = object_key(content_hash)

        def run() -> bool:
            try:
                self._client.head_object(Bucket=self._bucket, Key=key)
            except ClientError as exc:
                if _error_code(exc) in _MISSING_CODES:
                    return False
                raise
            return True

        return await _in_thread(run)

    async def stored(self, after: str, limit: int) -> StoredPage:
        page = PageBuilder(after, limit)

        def run() -> StoredPage:
            request: dict[str, Any] = {"Bucket": self._bucket, "Prefix": KEY_PREFIX}
            if page.start_after:
                request["StartAfter"] = page.start_after
            tokens: set[str] = set()
            while True:
                response = self._client.list_objects_v2(**request)
                truncated = response.get("IsTruncated")
                # An answer that does not say whether it is the whole rest is not a listing.
                if not isinstance(truncated, bool):
                    raise ContentStoreUnavailable
                for item in response.get("Contents", []):
                    if page.add(item["Key"], item.get("Size")):
                        return page.page()
                if not truncated:
                    return page.page()
                token = response.get("NextContinuationToken")
                if not token or token in tokens:
                    raise ContentStoreUnavailable
                tokens.add(token)
                request["ContinuationToken"] = token

        return await _in_thread(run)

    async def delete(
        self, content_hash: str, conn: psycopg.AsyncConnection[Any] | None = None
    ) -> None:
        validate_hash(content_hash)
        key = object_key(content_hash)
        await _to_its_end(lambda: self._delete_client.delete_object(Bucket=self._bucket, Key=key))
        await forget(self._connect, content_hash, conn)


async def ping(settings: Settings) -> bool:
    """A fresh client and one ``HeadBucket``. Raises ``ContentStoreUnavailable``."""
    client = _build_client(settings, requests=2, timeout=CHECK_TIMEOUT_SECONDS)
    bucket = settings.content_store_bucket
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS + 1):
            await _in_thread(lambda: client.head_bucket(Bucket=bucket))
    except TimeoutError:
        raise ContentStoreUnavailable from None
    return True


def content_store_check(settings: Settings) -> Callable[[], Awaitable[bool]]:
    """A readiness check that builds a short-lived client on every call (as the database check)."""

    async def check() -> bool:
        return await ping(settings)

    return check


def _no_ledger() -> Any:
    raise ContentStoreUnavailable


def main(argv: list[str]) -> int:
    """``python -m brain.core.s3_content_store ensure-bucket``: create the bucket if missing."""
    if argv != ["ensure-bucket"]:
        print("usage: python -m brain.core.s3_content_store ensure-bucket", file=sys.stderr)
        return 2
    try:
        asyncio.run(S3ContentStore(Settings(), _no_ledger).ensure_bucket())
    except (ContentStoreUnavailable, MissingSecret) as exc:
        print(f"ensure-bucket failed: {exc}", file=sys.stderr)
        return 1
    print("content store bucket ready")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
