import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.core.catalog import sources
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.content_store_support import (
    S3Backdoor,
    new_bucket_name,
    settings_for,
    write_secrets,
)
from tests.core.engine_support import Rig, make_rig
from tests.core.maintenance_support import Db


@dataclass(frozen=True)
class S3Env:
    """The real store of this test session: its settings (credentials as files) and back door."""

    settings: Settings
    secrets_dir: Path
    endpoint: str
    backdoor: S3Backdoor


@pytest.fixture(scope="session")
def s3_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[S3Env]:
    """A bucket of this session on the store named by ``BRAIN_TEST_S3_*``, removed afterwards.

    Skips locally and fails in CI when a variable is missing (``brain.testing.services``).
    """
    endpoint = services.require(services.S3_ENDPOINT)
    access_key = services.require(services.S3_ACCESS_KEY)
    secret_key = services.require(services.S3_SECRET_KEY)
    secrets_dir = write_secrets(tmp_path_factory.mktemp("store-secrets"), access_key, secret_key)
    bucket = new_bucket_name()
    settings = settings_for(secrets_dir, endpoint, bucket)
    backdoor = S3Backdoor(endpoint, bucket)
    backdoor.create_bucket()
    yield S3Env(settings, secrets_dir, endpoint, backdoor)
    with contextlib.suppress(Exception):
        backdoor.drop_bucket()


@pytest.fixture
async def jobs_url(migrated_database_url: str) -> str:
    """The migrated database with an empty ``jobs`` table (tests run one after another)."""
    async with await psycopg.AsyncConnection.connect(
        migrated_database_url, autocommit=True
    ) as conn:
        await conn.execute("TRUNCATE jobs")
    return migrated_database_url


@pytest.fixture
async def jconn(jobs_url: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """An autocommit connection: each queue call is its own transaction."""
    async with await psycopg.AsyncConnection.connect(jobs_url, autocommit=True) as conn:
        yield conn


@pytest.fixture
async def open_connection(
    jobs_url: str,
) -> AsyncIterator[Callable[[], Awaitable[psycopg.AsyncConnection[Any]]]]:
    """Open more autocommit connections (for concurrency tests); all are closed afterwards."""
    opened: list[psycopg.AsyncConnection[Any]] = []

    async def open_one() -> psycopg.AsyncConnection[Any]:
        conn = await psycopg.AsyncConnection.connect(jobs_url, autocommit=True)
        opened.append(conn)
        return conn

    yield open_one
    for conn in opened:
        await conn.close()


@pytest.fixture
async def pool(jobs_url: str) -> AsyncIterator[AsyncConnectionPool[psycopg.AsyncConnection[Any]]]:
    """A pool of autocommit connections; ``pool.connection`` is the worker's ``connect``."""
    pool = AsyncConnectionPool(
        jobs_url, kwargs={"autocommit": True}, min_size=1, max_size=24, open=False
    )
    await pool.open(wait=True)
    yield pool
    await pool.close()


@pytest.fixture
def engine_url() -> Iterator[str]:
    """A migrated database of the test's own (the engine tests queue and run real jobs, so no
    other test's sources, jobs or assets may be in it)."""
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url) as made:
        yield made


@pytest.fixture
async def mdb(engine_url: str) -> AsyncIterator[Db]:
    """A database of the test's own with one source and an autocommit connection (M12-9)."""
    async with await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as conn:
        created = await sources.upsert(conn, name="maint", connector_type="fake")
        yield Db(conn, engine_url, created.id)


@pytest.fixture
async def requests_conn(migrated_database_url: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """The migrated database in one transaction, which is rolled back: no operator request (M13-16)
    outlives its test, and none of another test counts for a bound."""
    async with await psycopg.AsyncConnection.connect(migrated_database_url) as conn:
        await conn.execute("SELECT 1")  # the transaction begins
        yield conn
        await conn.rollback()
