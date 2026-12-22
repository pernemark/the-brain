"""Helpers for the worker tests: settings for the test services, jobs, and log restoration.

Synthetic data only. Secrets are files in a test directory, never variables; the content store's
keys of the subprocess tests carry a canary so that a leak to stdout or stderr is found.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict

from brain.config import Settings
from brain.core import jobs

SECRET_CANARY = "LEAK-CANARY-SECRET"


def database_fields(url: str, secrets_dir: Path) -> dict[str, Any]:
    """The database settings for ``url``; its password is written to ``secrets_dir``."""
    parts = conninfo_to_dict(url)
    secrets_dir.mkdir(parents=True, exist_ok=True)
    (secrets_dir / "database_password").write_text(str(parts.get("password", "")) + "\n")
    return {
        "secrets_dir": secrets_dir,
        "database_host": str(parts["host"]),
        "database_port": int(str(parts.get("port", 5432))),
        "database_name": str(parts["dbname"]),
        "database_user": str(parts["user"]),
    }


def password_of(url: str) -> str:
    return str(conninfo_to_dict(url).get("password", ""))


def store_secrets(secrets_dir: Path, access_key: str, secret_key: str) -> None:
    (secrets_dir / "content_store_access_key").write_text(access_key + "\n")
    (secrets_dir / "content_store_secret_key").write_text(secret_key + "\n")


def settings_for(url: str, secrets_dir: Path, **fields: Any) -> Settings:
    secrets_dir.mkdir(parents=True, exist_ok=True)
    store_secrets(secrets_dir, f"{SECRET_CANARY}-access", f"{SECRET_CANARY}-secret")
    return Settings.model_validate(database_fields(url, secrets_dir) | fields)


async def enqueue(url: str, kind: str, key: str, payload: dict[str, Any] | None = None) -> UUID:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        return await jobs.enqueue(
            conn, kind, payload or {}, key, clock=lambda: datetime.now(UTC), max_attempts=5
        )


async def job_rows(url: str) -> list[tuple[Any, ...]]:
    """Every job with its state and lease fields, by id."""
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        cursor = await conn.execute(
            "SELECT id, kind, state, attempts, lease_owner, lease_until, updated_at "
            "FROM jobs ORDER BY id"
        )
        return [tuple(row) for row in await cursor.fetchall()]


async def state_of(url: str, job_id: UUID) -> str:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        found = await jobs.get(conn, job_id)
    assert found is not None
    return found.state


async def until(check: Callable[[], Awaitable[bool]], seconds: float = 30.0) -> None:
    async with asyncio.timeout(seconds):
        while not await check():
            await asyncio.sleep(0.05)


@contextlib.contextmanager
def restored_logging() -> Iterator[None]:
    """``brain.core.log.configure`` replaces the root handler and level; put them back."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    try:
        yield
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
