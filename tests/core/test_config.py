from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from brain.config import MissingSecret, Settings, read_secret

SENTINEL = "sentinel-secret-value-7f3a"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for key in [k for k in os.environ if k.startswith("BRAIN_")]:
        monkeypatch.delenv(key)


def test_defaults() -> None:
    settings = Settings()
    assert settings.http_host == "127.0.0.1"
    assert settings.http_port == 8000
    assert settings.log_level == "INFO"
    assert settings.secrets_dir == Path("/run/secrets")


def test_loads_from_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BRAIN_HTTP_HOST", "0.0.0.0")
    monkeypatch.setenv("BRAIN_HTTP_PORT", "9001")
    monkeypatch.setenv("BRAIN_LOG_LEVEL", "debug")
    monkeypatch.setenv("BRAIN_SECRETS_DIR", str(tmp_path))
    settings = Settings()
    assert settings.http_host == "0.0.0.0"
    assert settings.http_port == 9001
    assert settings.log_level == "DEBUG"
    assert settings.secrets_dir == tmp_path


@pytest.mark.parametrize(
    ("name", "value"), [("BRAIN_HTTP_PORT", "0"), ("BRAIN_HTTP_PORT", "70000")]
)
def test_rejects_invalid_port(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_rejects_invalid_log_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_LOG_LEVEL", "loud")
    with pytest.raises(ValidationError):
        Settings()


def test_does_not_read_dotenv_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("BRAIN_HTTP_PORT=1234\n")
    monkeypatch.chdir(tmp_path)
    assert Settings().http_port == 8000


def test_read_secret_strips_one_trailing_newline(tmp_path: Path) -> None:
    (tmp_path / "db_password").write_bytes(b"abc\n\n")
    (tmp_path / "plain").write_bytes(b"xyz")
    settings = Settings(secrets_dir=tmp_path)
    secret = read_secret("db_password", settings)
    assert isinstance(secret, SecretStr)
    assert secret.get_secret_value() == "abc\n"
    assert read_secret("plain", settings).get_secret_value() == "xyz"


def test_read_secret_uses_secrets_dir_from_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "token").write_text(f"{SENTINEL}\n")
    monkeypatch.setenv("BRAIN_SECRETS_DIR", str(tmp_path))
    assert read_secret("token").get_secret_value() == SENTINEL


def test_secret_in_environment_is_ignored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BRAIN_DB_PASSWORD", SENTINEL)
    monkeypatch.setenv("db_password", SENTINEL)
    monkeypatch.setenv("BRAIN_SECRETS_DIR", str(tmp_path))
    with pytest.raises(MissingSecret) as info:
        read_secret("db_password")
    assert SENTINEL not in str(info.value)
    assert not hasattr(Settings(), "db_password")


def test_missing_secret_names_file_not_value(tmp_path: Path) -> None:
    with pytest.raises(MissingSecret) as info:
        read_secret("absent", Settings(secrets_dir=tmp_path))
    assert str(tmp_path / "absent") in str(info.value)


def test_directory_empty_and_non_utf8_secrets_are_missing(tmp_path: Path) -> None:
    (tmp_path / "adir").mkdir()
    (tmp_path / "empty").write_bytes(b"\n")
    (tmp_path / "binary").write_bytes(SENTINEL.encode() + b"\xff\xfe")
    settings = Settings(secrets_dir=tmp_path)
    for name in ("adir", "empty", "binary"):
        with pytest.raises(MissingSecret) as info:
            read_secret(name, settings)
        assert SENTINEL not in str(info.value)
        assert info.value.__cause__ is None
        assert info.value.__context__ is None or info.value.__suppress_context__


@pytest.mark.parametrize(
    "name", ["", ".", "..", "../x", "a/b", "/etc/passwd", "a/../b", "a..b", "a\x00b", "a\\b"]
)
def test_rejects_unsafe_secret_names(tmp_path: Path, name: str) -> None:
    (tmp_path / "x").write_text(SENTINEL)
    with pytest.raises(ValueError, match="invalid secret name"):
        read_secret(name, Settings(secrets_dir=tmp_path))


def test_repr_and_logged_settings_never_contain_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "db_password").write_text(f"{SENTINEL}\n")
    settings = Settings(secrets_dir=tmp_path)
    secret = read_secret("db_password", settings)
    with caplog.at_level("INFO"):
        import logging

        logging.getLogger("t").info("settings=%s secret=%r", settings, secret)
    assert SENTINEL not in repr(settings)
    assert SENTINEL not in str(settings)
    assert SENTINEL not in repr(secret)
    assert SENTINEL not in str(secret)
    assert SENTINEL not in caplog.text
    assert SENTINEL not in repr(settings.model_dump())
