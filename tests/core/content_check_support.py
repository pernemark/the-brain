"""A world for the bucket check (M12-32): a database and a bucket of the test's own, since the
check reads all of both. Synthetic content only.

``Bench.hooked`` is the real adapter with hooks, so that a test can act at a fixed point of a run.
Objects and rows are made behind its back: the check's subject is their not agreeing.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict

from brain.config import Settings
from brain.core.content_check import Report, check
from brain.core.content_purge import blob_cutoff, purge_blobs
from brain.core.content_store import StoredPage, object_key
from brain.core.s3_content_store import S3ContentStore
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.conftest import S3Env
from tests.core.content_store_support import (
    S3Backdoor,
    new_bucket_name,
    provider,
    raw_client,
    settings_for,
)

OLD = timedelta(days=2)
Hook = Callable[[], Awaitable[None]]


class Hooked(S3ContentStore):
    """The adapter, stopping where a test says."""

    def __init__(self, settings: Settings, connect: Any) -> None:
        super().__init__(settings, connect)
        self.passes = 0
        self.pages = 0
        self.before_second_pass: Hook | None = None
        self.after_second_listing: Hook | None = None
        self.on_page: Callable[[int], Awaitable[None]] | None = None
        self.on_exists: Callable[[str], Awaitable[None]] | None = None

    async def stored(self, after: str, limit: int) -> StoredPage:
        self.passes += after == ""
        second = after == "" and self.passes == 2
        if second and self.before_second_pass is not None:
            await self.before_second_pass()
        self.pages += 1
        if self.on_page is not None:
            await self.on_page(self.pages)
        page = await super().stored(after, limit)
        if second and self.after_second_listing is not None:
            await self.after_second_listing()
        return page

    async def exists(self, content_hash: str) -> bool:
        if self.on_exists is not None:
            await self.on_exists(content_hash)
        return await super().exists(content_hash)


@dataclass
class Bench:
    url: str
    settings: Settings
    bucket: str
    endpoint: str
    client: Any

    def hooked(self) -> Hooked:
        return Hooked(self.settings, provider(self.url))

    # --- making the two sides disagree -----------------------------------------------------------

    def put_key(self, key: str, data: bytes = b"x") -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data)

    def object_only(self, data: bytes | None = None) -> str:
        """An object without a row."""
        data = secrets.token_bytes(32) if data is None else data
        content_hash = hashlib.sha256(data).hexdigest()
        self.put_key(object_key(content_hash), data)
        return content_hash

    def objects_only(self, count: int) -> list[str]:
        return [self.object_only() for _ in range(count)]

    async def row(self, content_hash: str, age: timedelta = OLD) -> None:
        await self.execute(
            "INSERT INTO content_objects (content_hash, size, media_type, stored_at) "
            "VALUES (%s, 32, 'text/plain', now() - %s)",
            content_hash,
            age,
        )

    async def rows_for(self, hashes: list[str], age: timedelta = OLD) -> None:
        await self.execute(
            "INSERT INTO content_objects (content_hash, size, media_type, stored_at) "
            "SELECT h, 32, 'text/plain', now() - %s FROM unnest(%s::text[]) h",
            age,
            hashes,
        )

    async def rows_only(self, count: int, age: timedelta = OLD) -> list[str]:
        """Rows without an object."""
        made = [hashlib.sha256(secrets.token_bytes(32)).hexdigest() for _ in range(count)]
        await self.rows_for(made, age)
        return made

    async def blobs(self, count: int, age: timedelta = OLD) -> list[str]:
        """Objects with their rows."""
        made = self.objects_only(count)
        await self.rows_for(made, age)
        return made

    async def revision_of(self, content_hash: str) -> None:
        await self.execute(
            "WITH s AS (INSERT INTO sources (name, connector_type) VALUES (%s, 'fake') "
            "RETURNING id), a AS (INSERT INTO assets (source_id, external_id, path) "
            "SELECT id, 'x', 'x' FROM s RETURNING id) "
            "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
            "SELECT id, '1', %s, 'fetched' FROM a",
            f"s-{secrets.token_hex(8)}",
            content_hash,
        )

    def delete_object(self, content_hash: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=object_key(content_hash))

    def empty_bucket(self) -> None:
        for key in self.keys():
            self.client.delete_object(Bucket=self.bucket, Key=key)

    # --- what there is ----------------------------------------------------------------------------

    def keys(self) -> list[str]:
        pages = self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket)
        return sorted(item["Key"] for page in pages for item in page.get("Contents", []))

    def objects(self) -> set[str]:
        return {key.rsplit("/", 1)[-1] for key in self.keys()}

    async def execute(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        async with provider(self.url)() as conn:
            cursor = await conn.execute(sql.encode(), params)
            return await cursor.fetchall() if cursor.description else []

    async def rows(self) -> list[tuple[Any, ...]]:
        return await self.execute("SELECT * FROM content_objects ORDER BY content_hash")

    async def hashes(self) -> set[str]:
        return {row[0] for row in await self.rows()}

    async def snapshot(self) -> tuple[list[str], list[tuple[Any, ...]]]:
        return self.keys(), await self.rows()

    async def agree(self) -> None:
        """Every object has a row and every row an object."""
        assert await self.hashes() == self.objects()

    # --- running ----------------------------------------------------------------------------------

    async def check(self, store: S3ContentStore | None = None, **flags: bool) -> Report:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            async with asyncio.timeout(120):
                return await check(conn, store or self.hooked(), **flags)

    async def purge_a_day_later(self) -> int:
        """Every row aged, then the purge's own function over the whole ledger."""
        await self.execute("UPDATE content_objects SET stored_at = now() - interval '2 days'")
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            row = await (await conn.execute("SELECT now()")).fetchone()
            assert row is not None
            return await purge_blobs(conn, self.hooked(), blob_cutoff(row[0]))

    async def waits_for_a_lock(self) -> None:
        """Until a statement of this database waits for a row lock or another transaction."""
        sql = (
            "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock'"
        )
        async with asyncio.timeout(30):
            while not await self.execute(sql):
                await asyncio.sleep(0.01)

    # --- the command ------------------------------------------------------------------------------

    def environment(self) -> dict[str, str]:
        """The settings as the variables of a process; the database password goes to its file."""
        database = conninfo_to_dict(self.url)
        secrets_dir = Path(str(self.settings.secrets_dir))
        (secrets_dir / "database_password").write_text(str(database.get("password", "")) + "\n")
        return {
            "BRAIN_SECRETS_DIR": str(secrets_dir),
            "BRAIN_DATABASE_HOST": str(database["host"]),
            "BRAIN_DATABASE_PORT": str(database["port"]),
            "BRAIN_DATABASE_NAME": str(database["dbname"]),
            "BRAIN_DATABASE_USER": str(database["user"]),
            "BRAIN_CONTENT_STORE_ENDPOINT": self.endpoint,
            "BRAIN_CONTENT_STORE_BUCKET": self.bucket,
            "BRAIN_CONTENT_STORE_REGION": "us-east-1",
        }


@contextlib.asynccontextmanager
async def bench_on(s3_env: S3Env) -> AsyncIterator[Bench]:
    access = services.require(services.S3_ACCESS_KEY)
    secret = services.require(services.S3_SECRET_KEY)
    bucket = new_bucket_name()
    backdoor = S3Backdoor(s3_env.endpoint, bucket)
    with temporary_database(services.database_url()) as url:
        backdoor.create_bucket()
        bench = Bench(
            url,
            settings_for(s3_env.secrets_dir, s3_env.endpoint, bucket),
            bucket,
            s3_env.endpoint,
            raw_client(s3_env.endpoint, access, secret),
        )
        try:
            yield bench
        finally:
            with contextlib.suppress(Exception):
                bench.empty_bucket()
                bench.client.delete_bucket(Bucket=bucket)
