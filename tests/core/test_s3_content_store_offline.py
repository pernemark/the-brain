"""The S3 adapter's settings, key rules and secret handling: no store, no database needed.

Sentinel credentials are written as secret files; every failure path is then searched for them.
"""

from __future__ import annotations

import logging
import socket
import traceback
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from brain.config import MissingSecret, Settings
from brain.core.content_store import (
    BlobRef,
    ContentStoreUnavailable,
    object_key,
    validate_hash,
)
from brain.core.health import default_checks, run_checks
from brain.core.s3_content_store import S3ContentStore, content_store_check
from brain.core.s3_content_store import main as s3_main
from tests.core.content_store_support import (
    no_database,
    settings_for,
    silent_database,
    write_secrets,
)

pytestmark = pytest.mark.anyio

ACCESS = "sentinel-access-key-4f1c9a"
SECRET = "sentinel-secret-key-b27e03d5"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for key in [k for k in os.environ if k.startswith(("BRAIN_CONTENT_STORE", "AWS_"))]:
        monkeypatch.delenv(key)


@pytest.fixture
def closed_port() -> Iterator[int]:
    """A loopback port nothing listens on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield int(sock.getsockname()[1])


@pytest.fixture
def offline(tmp_path: Path, closed_port: int) -> Settings:
    write_secrets(tmp_path, ACCESS, SECRET)
    return settings_for(tmp_path, f"http://127.0.0.1:{closed_port}", "brain-test-offline")


def test_settings_defaults() -> None:
    settings = Settings()
    assert settings.content_store_endpoint == "http://127.0.0.1:8333"
    assert settings.content_store_bucket == "brain-content"
    assert settings.content_store_region == "us-east-1"


def test_settings_come_from_brain_content_store_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_CONTENT_STORE_ENDPOINT", "https://store.example.test:9000/")
    monkeypatch.setenv("BRAIN_CONTENT_STORE_BUCKET", "my-bucket.1")
    monkeypatch.setenv("BRAIN_CONTENT_STORE_REGION", "eu-north-1")
    settings = Settings()
    assert settings.content_store_endpoint == "https://store.example.test:9000"
    assert settings.content_store_bucket == "my-bucket.1"
    assert settings.content_store_region == "eu-north-1"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("content_store_endpoint", "ftp://store.test"),
        ("content_store_endpoint", "store.test:9000"),
        ("content_store_endpoint", "http://"),
        ("content_store_endpoint", "http://store.test:99999"),
        ("content_store_endpoint", "http://store.test/prefix"),
        ("content_store_endpoint", f"http://user:{SECRET}@store.test"),
        ("content_store_endpoint", f"http://{ACCESS}@store.test"),
        ("content_store_endpoint", f"http://store.test?token={SECRET}"),
        ("content_store_bucket", "UPPER"),
        ("content_store_bucket", "ab"),
        ("content_store_bucket", "a/b/c"),
        ("content_store_bucket", "a..b"),
        ("content_store_bucket", "192.168.0.1"),
        ("content_store_region", ""),
        ("content_store_region", "us east"),
    ],
)
def test_bad_settings_are_refused_without_repeating_the_value(name: str, value: str) -> None:
    with pytest.raises(ValidationError) as caught:
        Settings.model_validate({name: value})
    assert SECRET not in str(caught.value)
    assert ACCESS not in str(caught.value)
    assert value == "" or value not in str(caught.value)


def test_no_credential_is_a_setting() -> None:
    assert not [
        name
        for name in Settings.model_fields
        if name not in ("secrets_dir", "source_secrets_dir")  # directories, not credentials
        and ("key" in name or "secret" in name)
    ]


@pytest.mark.parametrize("good", ["a" * 64, "0123456789abcdef" * 4, hex(2**255)[2:].zfill(64)])
def test_object_key_shape(good: str) -> None:
    assert object_key(good) == f"sha256/{good[:2]}/{good}"
    assert validate_hash(good) == good


@pytest.mark.parametrize(
    "bad",
    [
        "../x",
        "",
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "a" * 63 + "\n",
        "g" * 64,
        "/" * 64,
        "a" * 62 + "/.",
    ],
)
def test_object_key_refuses_anything_but_lower_case_sha256_hex(bad: str) -> None:
    with pytest.raises(ValueError, match="content hash"):
        object_key(bad)


def test_object_key_refuses_a_non_string() -> None:
    with pytest.raises(ValueError, match="content hash"):
        object_key(b"a" * 64)  # type: ignore[arg-type]


def test_blob_ref_validates() -> None:
    BlobRef("a" * 64, 0, "text/plain")
    for args in [("A" * 64, 1, "text/plain"), ("a" * 64, -1, "text/plain"), ("a" * 64, 1, "x")]:
        with pytest.raises(ValueError):  # noqa: PT011 (messages are fixed; the type is the contract)
            BlobRef(*args)


async def test_a_bad_hash_fails_before_any_request(offline: Settings) -> None:
    """The endpoint refuses connections; a request would raise ContentStoreUnavailable instead."""
    store = S3ContentStore(offline, no_database)
    for bad in ("../x", "A" * 64, "a" * 63):
        with pytest.raises(ValueError, match="content hash"):
            await store.get(bad)
        with pytest.raises(ValueError, match="content hash"):
            await store.exists(bad)
        with pytest.raises(ValueError, match="content hash"):
            await store.delete(bad)
    with pytest.raises(ValueError, match="media type"):
        await store.put(b"x", "no-slash")


async def test_unreachable_store_raises_fixed_text_without_credentials(
    offline: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    store = S3ContentStore(offline, no_database)
    caplog.set_level(logging.DEBUG)
    for call in (
        S3ContentStore(offline, silent_database).put(b"data", "text/plain"),
        store.get("a" * 64),
        store.exists("a" * 64),
        store.delete("a" * 64),
        store.ensure_bucket(),
    ):
        with pytest.raises(ContentStoreUnavailable) as caught:
            await call
        text = "".join(traceback.format_exception(caught.value))
        assert caught.value.__cause__ is None
        assert caught.value.__suppress_context__
        assert "During handling" not in text
        assert str(caught.value) == "content store unavailable"
        for secret in (ACCESS, SECRET):
            assert secret not in text
            assert secret not in repr(caught.value)
    everything = caplog.text + " ".join(str(vars(record)) for record in caplog.records)
    assert SECRET not in everything
    assert ACCESS not in everything
    assert SECRET not in repr(store)
    assert ACCESS not in repr(store)


async def test_credentials_come_only_from_the_secret_files(
    tmp_path: Path, closed_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "BRAIN_CONTENT_STORE_ACCESS_KEY"):
        monkeypatch.setenv(name, ACCESS)
    monkeypatch.setenv("BRAIN_CONTENT_STORE_SECRET_KEY", SECRET)
    settings = settings_for(tmp_path, f"http://127.0.0.1:{closed_port}", "brain-test-offline")
    with pytest.raises(MissingSecret) as caught:
        S3ContentStore(settings, no_database)
    assert "content_store_access_key" in str(caught.value)
    assert SECRET not in str(caught.value)
    assert ACCESS not in str(caught.value)


async def test_missing_secret_file_fails_the_readiness_check(
    tmp_path: Path, closed_port: int
) -> None:
    settings = settings_for(tmp_path, f"http://127.0.0.1:{closed_port}", "brain-test-offline")
    assert await run_checks({"content_store": content_store_check(settings)}) == {
        "content_store": False
    }


async def test_unreachable_store_fails_the_readiness_check(
    offline: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert await run_checks({"content_store": content_store_check(offline)}) == {
        "content_store": False
    }
    assert SECRET not in caplog.text
    assert ACCESS not in caplog.text


def test_default_checks_include_the_content_store(offline: Settings) -> None:
    checks = default_checks(offline)
    assert list(checks) == ["database", "content_store"]


def test_ensure_bucket_command_reports_failure_without_credentials(
    offline: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BRAIN_SECRETS_DIR", str(offline.secrets_dir))
    monkeypatch.setenv("BRAIN_CONTENT_STORE_ENDPOINT", offline.content_store_endpoint)
    assert s3_main(["ensure-bucket"]) == 1
    captured = capsys.readouterr()
    assert "ensure-bucket failed: content store unavailable" in captured.err
    assert ACCESS not in captured.out + captured.err
    assert SECRET not in captured.out + captured.err


def test_ensure_bucket_command_without_secret_files_names_the_file_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BRAIN_SECRETS_DIR", str(tmp_path))
    assert s3_main(["ensure-bucket"]) == 1
    assert "content_store_access_key" in capsys.readouterr().err


def test_ensure_bucket_command_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert s3_main([]) == 2
    assert s3_main(["other"]) == 2
    assert "usage" in capsys.readouterr().err
