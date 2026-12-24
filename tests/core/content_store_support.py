"""Shared helpers for the content store tests: connections, settings and the S3 back door."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol

import boto3
import psycopg
from botocore.config import Config

from brain.config import Settings
from brain.core.content_store import object_key
from brain.testing import services


def provider(url: str) -> Any:
    """A ``ConnectionProvider`` on the (already loopback-checked) test database URL."""

    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            yield conn

    return connect


def no_database() -> Any:
    """A ``ConnectionProvider`` for a test that must not touch the ledger."""
    raise AssertionError("this test must not reach the database")


@asynccontextmanager
async def silent_database() -> AsyncIterator[Any]:
    """A ``ConnectionProvider`` whose statements do nothing, for a test of the store alone."""

    class Silent:
        async def execute(self, *_: object) -> None:
            return None

    yield Silent()


@asynccontextmanager
async def broken_database() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """A ``ConnectionProvider`` whose database is down."""
    raise RuntimeError("ledger down")
    yield  # pragma: no cover (makes this a generator)


async def ledger_rows(url: str, content_hash: str) -> list[tuple[Any, ...]]:
    async with provider(url)() as conn:
        cursor = await conn.execute(
            "SELECT content_hash, size, media_type, stored_at FROM content_objects "
            "WHERE content_hash = %s",
            (content_hash,),
        )
        rows: list[tuple[Any, ...]] = await cursor.fetchall()
        return rows


async def set_age(url: str, content_hash: str, age: timedelta) -> None:
    """Move the blob's stored time back: it was last put ``age`` ago, by the database's clock."""
    async with provider(url)() as conn:
        await conn.execute(
            "UPDATE content_objects SET stored_at = now() - %s WHERE content_hash = %s",
            (age, content_hash),
        )


def write_secrets(directory: Path, access_key: str, secret_key: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "content_store_access_key").write_text(access_key + "\n")
    (directory / "content_store_secret_key").write_text(secret_key + "\n")
    return directory


def settings_for(directory: Path, endpoint: str, bucket: str) -> Settings:
    return Settings(
        secrets_dir=directory,
        content_store_endpoint=endpoint,
        content_store_bucket=bucket,
        content_store_region="us-east-1",
    )


def new_bucket_name() -> str:
    return f"brain-test-{secrets.token_hex(6)}"


def raw_client(endpoint: str, access_key: str, secret_key: str) -> Any:
    """A client of the test store that bypasses the adapter, for the back door and clean-up."""
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


class Backdoor(Protocol):
    """What the contract test needs to do to a store behind its back."""

    def keys(self, content_hash: str) -> list[str]: ...

    def overwrite(self, content_hash: str, data: bytes) -> None: ...


class S3Backdoor:
    def __init__(self, endpoint: str, bucket: str) -> None:
        self._client = raw_client(
            endpoint,
            services.require(services.S3_ACCESS_KEY),
            services.require(services.S3_SECRET_KEY),
        )
        self._bucket = bucket

    def keys(self, content_hash: str) -> list[str]:
        listing = self._client.list_objects_v2(
            Bucket=self._bucket, Prefix=f"sha256/{content_hash[:2]}/"
        )
        found = [item["Key"] for item in listing.get("Contents", [])]
        return sorted(key for key in found if content_hash in key)

    def overwrite(self, content_hash: str, data: bytes) -> None:
        self._client.put_object(Bucket=self._bucket, Key=object_key(content_hash), Body=data)

    def create_bucket(self) -> None:
        self._client.create_bucket(Bucket=self._bucket)

    def drop_bucket(self) -> None:
        listing = self._client.list_objects_v2(Bucket=self._bucket)
        for item in listing.get("Contents", []):
            self._client.delete_object(Bucket=self._bucket, Key=item["Key"])
        self._client.delete_bucket(Bucket=self._bucket)
