import logging
import socket
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from brain.api.app import create_app
from brain.config import MissingSecret, Settings
from brain.core import db
from brain.core.db import Database, DatabaseUnavailable, connection_kwargs, ping
from brain.core.health import default_checks, run_checks

pytestmark = pytest.mark.anyio

PASSWORD = "sentinel-db-password-0123"


def _free_loopback_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _settings(secrets_dir: Path, **overrides: object) -> Settings:
    return Settings(secrets_dir=secrets_dir, **overrides)  # type: ignore[arg-type]


@pytest.fixture
def secrets_dir(tmp_path: Path) -> Path:
    (tmp_path / "database_password").write_text(PASSWORD + "\n")
    return tmp_path


@pytest.fixture
def real_settings(migrated_database_url: str, secrets_dir: Path) -> Settings:
    """Settings that point at the real test database, with its password in a secret file."""
    parts = conninfo_to_dict(migrated_database_url)
    (secrets_dir / "database_password").write_text(str(parts["password"]))
    return _settings(
        secrets_dir,
        database_host=str(parts["host"]),
        database_port=int(str(parts["port"])),
        database_name=str(parts["dbname"]),
        database_user=str(parts["user"]),
    )


def test_connection_kwargs_read_the_password_from_the_secret_file(secrets_dir: Path) -> None:
    kwargs = connection_kwargs(_settings(secrets_dir, database_host="db.example.test"))
    assert kwargs["password"] == PASSWORD
    assert kwargs["host"] == "db.example.test"
    assert kwargs["user"] == "brain"
    assert kwargs["dbname"] == "brain"


def test_password_in_the_environment_is_ignored(
    monkeypatch: pytest.MonkeyPatch, secrets_dir: Path
) -> None:
    monkeypatch.setenv("BRAIN_DATABASE_PASSWORD", "from-the-environment")
    monkeypatch.setenv("PGPASSWORD", "from-pgpassword")
    assert connection_kwargs(_settings(secrets_dir))["password"] == PASSWORD


def test_settings_have_no_password_field() -> None:
    assert not any("password" in name for name in Settings.model_fields)
    assert "password" not in repr(Settings()).lower()


def test_missing_secret_raises_without_a_value(tmp_path: Path) -> None:
    with pytest.raises(MissingSecret) as info:
        connection_kwargs(_settings(tmp_path))
    assert "database_password" in str(info.value)


def test_pool_bounds_are_validated(secrets_dir: Path) -> None:
    with pytest.raises(ValueError, match="database_pool_min"):
        _settings(secrets_dir, database_pool_min=5, database_pool_max=2)


def test_database_repr_hides_the_password(secrets_dir: Path) -> None:
    database = Database(_settings(secrets_dir))
    assert PASSWORD not in repr(database)
    assert PASSWORD not in str(database)


async def test_ping_failure_is_a_generic_error_without_connection_data(
    secrets_dir: Path,
) -> None:
    settings = _settings(secrets_dir, database_port=_free_loopback_port())
    with pytest.raises(DatabaseUnavailable) as info:
        await ping(settings)
    text = repr(info.value) + str(info.value)
    assert PASSWORD not in text
    assert "127.0.0.1" not in text
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


async def test_ping_with_a_missing_secret_fails_without_a_value(tmp_path: Path) -> None:
    with pytest.raises(MissingSecret):
        await ping(_settings(tmp_path))


async def test_database_check_is_failed_when_postgresql_is_down(
    secrets_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _settings(secrets_dir, database_port=_free_loopback_port())
    caplog.set_level(logging.DEBUG)
    results = await run_checks({"database": default_checks(settings)["database"]})
    assert results == {"database": False}
    assert PASSWORD not in caplog.text
    assert "127.0.0.1" not in caplog.text


async def test_database_check_times_out(monkeypatch: pytest.MonkeyPatch, secrets_dir: Path) -> None:
    async def hang(**kwargs: object) -> None:
        import asyncio

        await asyncio.sleep(30)

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", hang)
    monkeypatch.setattr(db, "CHECK_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(DatabaseUnavailable):
        await ping(_settings(secrets_dir))


async def test_readyz_is_503_when_postgresql_is_down(secrets_dir: Path) -> None:
    settings = _settings(secrets_dir, database_port=_free_loopback_port())
    transport = httpx.ASGITransport(app=create_app(settings), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "failed"
    assert body["checks"]["database"] == "failed"
    assert PASSWORD not in response.text
    assert "127.0.0.1" not in response.text


async def test_readyz_is_503_without_the_secret_file(tmp_path: Path) -> None:
    transport = httpx.ASGITransport(app=create_app(_settings(tmp_path)), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/readyz")
    assert response.status_code == 503
    assert str(tmp_path) not in response.text


async def test_ping_and_readyz_against_real_postgresql(real_settings: Settings) -> None:
    assert await ping(real_settings) is True
    # The content store is covered by tests/core/test_s3_content_store.py; only the database here.
    checks = {"database": default_checks(real_settings)["database"]}
    transport = httpx.ASGITransport(app=create_app(real_settings, checks))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok"}}


async def test_wrong_password_fails_the_check(real_settings: Settings) -> None:
    (real_settings.secrets_dir / "database_password").write_text("not-the-password")
    checks = {"database": default_checks(real_settings)["database"]}
    assert (await run_checks(checks)) == {"database": False}


async def test_pool_runs_queries_and_closes(real_settings: Settings) -> None:
    database = Database(real_settings)
    await database.open()
    try:
        async with database.connection() as conn:
            cursor = await conn.execute("SELECT version FROM schema_migrations ORDER BY version")
            versions = [row[0] for row in await cursor.fetchall()]
            assert versions == list(range(1, len(versions) + 1))  # every shipped migration
            assert versions
        assert PASSWORD not in repr(database)
    finally:
        await database.close()


async def _write_then_fail(database: Database) -> None:
    async with database.connection() as conn:
        await conn.execute("CREATE TABLE scratch (x int)")
        await conn.execute("INSERT INTO scratch VALUES (1)")
        raise RuntimeError("boom")


async def test_pool_transaction_rolls_back_on_error(real_settings: Settings) -> None:
    database = Database(real_settings)
    await database.open()
    try:
        with pytest.raises(RuntimeError):
            await _write_then_fail(database)
        async with database.connection() as conn:
            with pytest.raises(psycopg.errors.UndefinedTable):
                await conn.execute("SELECT * FROM scratch")
    finally:
        await database.close()
