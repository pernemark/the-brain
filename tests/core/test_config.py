from pathlib import Path
from typing import Any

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


def test_an_unreadable_secret_leaves_nothing_of_the_file_in_the_error(tmp_path: Path) -> None:
    """Also not as the context, which ``from None`` hides from a traceback and nothing else."""
    (tmp_path / "binary").write_bytes(SENTINEL.encode() + b"\xff\xfe")
    for name in ("binary", "absent"):
        with pytest.raises(MissingSecret) as info:
            read_secret(name, Settings(secrets_dir=tmp_path))
        chain: list[BaseException] = []
        left: list[BaseException | None] = [info.value]
        while left:
            error = left.pop()
            if error is not None:
                chain.append(error)
                left += [error.__cause__, error.__context__]
        assert SENTINEL not in repr(chain)
        assert chain == [info.value]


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


# --- embeddings (M08-1 criterion 4); every value here is synthetic --------------------------------

EMBEDDINGS: dict[str, Any] = {
    "embeddings_endpoint": "http://127.0.0.1:9",
    "embeddings_model": "test-model",
    "embeddings_model_version": "1",
    "embeddings_dimension": 8,
}


def test_embeddings_defaults_name_no_model_vendor_or_host() -> None:
    settings = Settings()
    assert settings.embeddings_endpoint is None
    assert settings.embeddings_model is None
    assert settings.embeddings_model_version is None
    assert settings.embeddings_dimension is None
    assert settings.embeddings_query_prefix == ""
    assert settings.embeddings_document_prefix == ""
    assert settings.embeddings_batch_size == 32
    assert settings.embeddings_max_text_chars == 8192
    assert settings.embeddings_timeout_seconds == 30.0
    assert settings.embeddings_max_attempts == 3
    assert settings.embeddings_credential_ref is None


@pytest.mark.parametrize(
    "missing", ["embeddings_model", "embeddings_model_version", "embeddings_dimension"]
)
def test_an_endpoint_needs_the_whole_model_space(missing: str) -> None:
    values = {**EMBEDDINGS}
    del values[missing]
    with pytest.raises(ValidationError):
        Settings(**values)


def test_a_model_space_without_an_endpoint_is_allowed_and_a_bad_one_is_not() -> None:
    assert Settings(embeddings_model="m").embeddings_endpoint is None
    with pytest.raises(ValidationError):
        Settings(embeddings_model="m", embeddings_model_version="1", embeddings_dimension=0)


@pytest.mark.parametrize(
    ("name", "ok", "refused"),
    [
        ("embeddings_batch_size", [1, 256], [0, 257, True]),
        ("embeddings_max_text_chars", [1, 100_000], [0, 100_001, True]),
        ("embeddings_timeout_seconds", [0.001, 300.0], [0, -1.0, 300.5, True]),
        ("embeddings_max_attempts", [1, 5], [0, 6, True]),
        ("embeddings_dimension", [1, 4096], [0, 4097, True]),
    ],
)
def test_embeddings_bounds(name: str, ok: list[object], refused: list[object]) -> None:
    for value in ok:
        assert getattr(Settings(**{**EMBEDDINGS, name: value}), name) == value
    for value in refused:
        with pytest.raises(ValidationError):
            Settings(**{**EMBEDDINGS, name: value})


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://user:pass@127.0.0.1:9",
        "http://127.0.0.1:9?x=1",
        "http://127.0.0.1:9#frag",
        "ftp://127.0.0.1:9",
        "http:///x",
        "127.0.0.1:9",
        "http://127.0.0.1:9/emb/",
        "http://127.0.0.1:9/a/../b",
    ],
)
def test_a_bad_endpoint_is_refused_and_not_echoed(endpoint: str) -> None:
    with pytest.raises(ValidationError) as info:
        Settings(**{**EMBEDDINGS, "embeddings_endpoint": endpoint})
    assert endpoint not in str(info.value)
    assert "pass" not in str(info.value)


@pytest.mark.parametrize(
    "endpoint", ["https://emb.example.test", "http://127.0.0.1:9/emb", "http://[::1]:9/a/b"]
)
def test_a_good_endpoint_with_an_optional_path_prefix(endpoint: str) -> None:
    assert (
        Settings(**{**EMBEDDINGS, "embeddings_endpoint": endpoint}).embeddings_endpoint == endpoint
    )


def test_a_trailing_slash_on_a_bare_endpoint_is_dropped() -> None:
    settings = Settings(**{**EMBEDDINGS, "embeddings_endpoint": "http://127.0.0.1:9/"})
    assert settings.embeddings_endpoint == "http://127.0.0.1:9"


@pytest.mark.parametrize("ref", ["../x", "a/b", "x" * 39 + "=", "", "a b"])
def test_a_credential_ref_is_a_secret_name_only(ref: str) -> None:
    with pytest.raises(ValidationError):
        Settings(embeddings_credential_ref=ref)


def test_a_credential_ref_that_is_a_name_is_kept() -> None:
    assert Settings(embeddings_credential_ref="embeddings_token").embeddings_credential_ref == (
        "embeddings_token"
    )


@pytest.mark.parametrize("prefix", ["a\nb", "x" * 65, "\x00"])
def test_a_bad_prefix_is_refused(prefix: str) -> None:
    with pytest.raises(ValidationError):
        Settings(**{**EMBEDDINGS, "embeddings_query_prefix": prefix})


def test_the_repr_holds_no_embeddings_text() -> None:
    settings = Settings(
        **{
            **EMBEDDINGS,
            "embeddings_endpoint": "http://127.0.0.1:9/PATHCANARY",
            "embeddings_query_prefix": "QUERYCANARY",
            "embeddings_document_prefix": "DOCCANARY",
            "embeddings_credential_ref": "REFCANARY",
        }
    )
    text = repr(settings) + str(settings)
    for canary in ("PATHCANARY", "QUERYCANARY", "DOCCANARY", "REFCANARY"):
        assert canary not in text


def test_the_settings_are_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_EMBEDDINGS_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setenv("BRAIN_EMBEDDINGS_MODEL", "test-model")
    monkeypatch.setenv("BRAIN_EMBEDDINGS_MODEL_VERSION", "1")
    monkeypatch.setenv("BRAIN_EMBEDDINGS_DIMENSION", "8")
    monkeypatch.setenv("BRAIN_EMBEDDINGS_MAX_ATTEMPTS", "2")
    settings = Settings()
    assert (settings.embeddings_dimension, settings.embeddings_max_attempts) == (8, 2)


@pytest.mark.parametrize(
    "value",
    [
        "ftp://tika:9998",
        "http://user:pw@tika:9998",
        "http://tika:9998?x=1",
        "http://tika:9998#f",
        "tika:9998",
        "",
    ],
)
def test_a_tika_endpoint_that_is_not_a_plain_base_url_is_refused(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_TIKA_ENDPOINT", value)
    with pytest.raises(ValidationError) as caught:
        Settings()
    assert "pw@" not in str(caught.value)


def test_the_tika_endpoint_is_read_and_not_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().tika_endpoint is None
    monkeypatch.setenv("BRAIN_TIKA_ENDPOINT", "http://tika-host:9998")
    settings = Settings()
    assert settings.tika_endpoint == "http://tika-host:9998"
    assert "tika-host" not in repr(settings)


@pytest.mark.parametrize(
    "value",
    [
        "ftp://office:8000",
        "http://user:pw@office:8000",
        "http://office:8000?x=1",
        "office:8000",
        "",
    ],
)
def test_an_office_extractor_endpoint_that_is_not_a_plain_base_url_is_refused(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_OFFICE_EXTRACTOR_ENDPOINT", value)
    with pytest.raises(ValidationError) as caught:
        Settings()
    assert "pw@" not in str(caught.value)


def test_the_office_extractor_endpoint_is_read_and_not_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings().office_extractor_endpoint is None
    monkeypatch.setenv("BRAIN_OFFICE_EXTRACTOR_ENDPOINT", "http://office-host:8000")
    settings = Settings()
    assert settings.office_extractor_endpoint == "http://office-host:8000"
    assert "office-host" not in repr(settings)
