"""The S3 adapter against the real store of the test session (``BRAIN_TEST_S3_*``).

Skips locally and fails in CI when the variables are missing. The contract itself is in
``test_content_store_contract.py``; this module covers what only a real store can show.
"""

from __future__ import annotations

import contextlib
import logging
import secrets
import traceback
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from brain.api.app import create_app
from brain.core.content_store import ContentStoreUnavailable, hash_bytes
from brain.core.health import run_checks
from brain.core.s3_content_store import S3ContentStore, content_store_check
from brain.core.s3_content_store import main as s3_main
from tests.core.conftest import S3Env
from tests.core.content_store_support import (
    S3Backdoor,
    broken_database,
    ledger_rows,
    new_bucket_name,
    no_database,
    provider,
    settings_for,
    write_secrets,
)

pytestmark = pytest.mark.anyio

WRONG_ACCESS = "sentinel-wrong-access-key-91d2"
WRONG_SECRET = "sentinel-wrong-secret-key-5c7e"


async def test_ensure_bucket_is_idempotent(s3_env: S3Env) -> None:
    store = S3ContentStore(s3_env.settings, no_database)
    await store.ensure_bucket()
    await store.ensure_bucket()
    assert await run_checks({"content_store": content_store_check(s3_env.settings)}) == {
        "content_store": True
    }


async def test_a_new_bucket_is_created_by_ensure_bucket(s3_env: S3Env, tmp_path: Path) -> None:
    other = s3_env.settings.model_copy(update={"content_store_bucket": new_bucket_name()})
    assert await run_checks({"content_store": content_store_check(other)}) == {
        "content_store": False
    }
    await S3ContentStore(other, no_database).ensure_bucket()
    assert await run_checks({"content_store": content_store_check(other)}) == {
        "content_store": True
    }
    S3Backdoor(s3_env.endpoint, other.content_store_bucket).drop_bucket()


@pytest.mark.parametrize("which", ["secret", "access", "both"])
async def test_wrong_credentials_fail_without_leaking_them(
    s3_env: S3Env, tmp_path: Path, caplog: pytest.LogCaptureFixture, which: str
) -> None:
    good_access = (s3_env.secrets_dir / "content_store_access_key").read_text().strip()
    good_secret = (s3_env.secrets_dir / "content_store_secret_key").read_text().strip()
    directory = write_secrets(
        tmp_path,
        WRONG_ACCESS if which in ("access", "both") else good_access,
        WRONG_SECRET if which in ("secret", "both") else good_secret,
    )
    settings = settings_for(directory, s3_env.endpoint, s3_env.settings.content_store_bucket)
    store = S3ContentStore(settings, no_database)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ContentStoreUnavailable) as caught:
        await store.get("a" * 64)
    text = "".join(traceback.format_exception(caught.value)) + repr(store)
    text += caplog.text + " ".join(str(vars(record)) for record in caplog.records)
    for secret in (WRONG_ACCESS, WRONG_SECRET, good_access, good_secret):
        assert secret not in text
    assert await run_checks({"content_store": content_store_check(settings)}) == {
        "content_store": False
    }


async def test_debug_logging_of_the_client_library_never_holds_content_or_keys(
    s3_env: S3Env, migrated_database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    marker = secrets.token_hex(16)
    access = (s3_env.secrets_dir / "content_store_access_key").read_text().strip()
    secret = (s3_env.secrets_dir / "content_store_secret_key").read_text().strip()
    store = S3ContentStore(s3_env.settings, provider(migrated_database_url))
    caplog.set_level(logging.DEBUG)
    ref = await store.put(f"document body {marker}".encode(), "text/plain")
    await store.get(ref.content_hash)
    await store.exists(ref.content_hash)
    await store.delete(ref.content_hash)
    logged = caplog.text + " ".join(str(vars(record)) for record in caplog.records)
    assert marker not in logged
    assert access not in logged
    assert secret not in logged


async def test_a_ledger_failure_after_the_object_is_written_is_retried_by_the_next_put(
    s3_env: S3Env, migrated_database_url: str
) -> None:
    data = secrets.token_bytes(32)
    opened = 0

    @contextlib.asynccontextmanager
    async def down_after_the_object() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        nonlocal opened
        opened += 1
        async with (provider(migrated_database_url) if opened == 1 else broken_database)() as conn:
            yield conn

    with pytest.raises(RuntimeError):
        await S3ContentStore(s3_env.settings, down_after_the_object).put(data, "text/plain")
    content_hash = hash_bytes(data)
    assert len(s3_env.backdoor.keys(content_hash)) == 1
    assert await ledger_rows(migrated_database_url, content_hash) == []
    store = S3ContentStore(s3_env.settings, provider(migrated_database_url))
    ref = await store.put(data, "text/plain")
    assert len(await ledger_rows(migrated_database_url, ref.content_hash)) == 1
    assert len(s3_env.backdoor.keys(ref.content_hash)) == 1


async def test_no_object_is_written_while_the_ledger_is_down(s3_env: S3Env) -> None:
    data = secrets.token_bytes(32)
    with pytest.raises(RuntimeError):
        await S3ContentStore(s3_env.settings, broken_database).put(data, "text/plain")
    assert s3_env.backdoor.keys(hash_bytes(data)) == []


def test_ensure_bucket_command_creates_the_bucket(
    s3_env: S3Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bucket = new_bucket_name()
    monkeypatch.setenv("BRAIN_SECRETS_DIR", str(s3_env.secrets_dir))
    monkeypatch.setenv("BRAIN_CONTENT_STORE_ENDPOINT", s3_env.endpoint)
    monkeypatch.setenv("BRAIN_CONTENT_STORE_BUCKET", bucket)
    assert s3_main(["ensure-bucket"]) == 0
    assert s3_main(["ensure-bucket"]) == 0
    assert "bucket ready" in capsys.readouterr().out
    S3Backdoor(s3_env.endpoint, bucket).drop_bucket()


async def test_readyz_is_200_with_database_and_content_store(
    s3_env: S3Env, migrated_database_url: str, tmp_path: Path
) -> None:
    """The service's default checks, against the real PostgreSQL and the real store."""
    parts = conninfo_to_dict(migrated_database_url)
    for name in ("content_store_access_key", "content_store_secret_key"):
        (tmp_path / name).write_text((s3_env.secrets_dir / name).read_text())
    (tmp_path / "database_password").write_text(str(parts["password"]))
    settings = s3_env.settings.model_copy(
        update={
            "secrets_dir": tmp_path,
            "database_host": str(parts["host"]),
            "database_port": int(str(parts["port"])),
            "database_name": str(parts["dbname"]),
            "database_user": str(parts["user"]),
        }
    )
    transport = httpx.ASGITransport(app=create_app(settings))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "content_store": "ok"}}
    # The same app with the store's bucket gone: 503, and the body names no bucket or endpoint.
    gone = settings.model_copy(update={"content_store_bucket": new_bucket_name()})
    transport = httpx.ASGITransport(app=create_app(gone), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        failed = await client.get("/readyz")
    assert failed.status_code == 503
    assert failed.json()["checks"] == {"database": "ok", "content_store": "failed"}
    assert gone.content_store_bucket not in failed.text
