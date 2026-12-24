"""No value, name, field or path leaves with an error or a log record (M13-2 criterion 10, decision
11), on the real filesystem. Synthetic canaries only."""

from __future__ import annotations

import logging
import os
import secrets
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from brain.config import Settings
from brain.core.catalog.errors import InvalidInput
from brain.core.connector_api import SecretUnavailable
from brain.core.log import JsonFormatter
from brain.core.secret_refs import MAX_SECRET_BYTES, Secret, settings_secret
from brain.core.source_secret_names_policy import source_secret_name
from brain.core.source_secrets import (
    SourceSecretsUnavailable,
    delete_all,
    drop,
    put_in_place,
    store,
    stored_fields,
)
from tests.core.source_secret_support import SOURCE_A, SOURCE_B, reader_of, value_of

FIELD = f"canary_{secrets.token_hex(6)}"
VALUE = f"LEAK-CANARY-{secrets.token_hex(8)}"
DIRECTORY = f"canarydir-{secrets.token_hex(6)}"
CANARIES = (FIELD, VALUE, DIRECTORY, "LEAK-CANARY", "canary_", "canarydir", SOURCE_B.hex)
NAME = source_secret_name(SOURCE_A, FIELD)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    base = tmp_path / DIRECTORY
    (base / "secrets").mkdir(parents=True)
    (base / "entered").mkdir()
    return Settings(secrets_dir=base / "secrets", source_secrets_dir=base / "entered")


def every_error(error: BaseException) -> list[BaseException]:
    """The error and all it chains, suppressed contexts included."""
    seen: list[BaseException] = []
    waiting: list[BaseException | None] = [error]
    while waiting:
        found = waiting.pop()
        if found is not None and all(found is not one for one in seen):
            seen.append(found)
            waiting += [found.__cause__, found.__context__]
    return seen


def assert_silent(call: Callable[[], object], caplog: pytest.LogCaptureFixture) -> None:
    """``call`` fails, and nothing it raises or logs holds a canary."""
    caplog.clear()
    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises((InvalidInput, SourceSecretsUnavailable, SecretUnavailable)) as info,
    ):
        call()
    said = [JsonFormatter().format(record) + repr(vars(record)) for record in caplog.records]
    for error in every_error(info.value):
        said += [str(error), repr(error), repr(error.args), repr(getattr(error, "object", ""))]
        said += traceback.format_exception_only(error)
    for text in said:
        for canary in CANARIES:
            assert canary not in text


def broken(*_: Any, **__: Any) -> None:
    raise PermissionError(13, "injected", f"{DIRECTORY}/{NAME}")


@pytest.mark.parametrize("name", ["listdir", "write", "fchmod", "fsync", "rename"])
def test_a_failing_store_says_nothing(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    monkeypatch.setattr(os, name, broken)
    assert_silent(lambda: store(settings, SOURCE_A, FIELD, Secret(VALUE)), caplog)


def test_the_two_steps_say_nothing_when_they_fail(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """M12-62: a failing rename and a temporary file that stays."""
    written = store(settings, SOURCE_A, FIELD, Secret(VALUE), False)
    for name in ("rename", "unlink"):
        monkeypatch.setattr(os, name, broken)
    assert_silent(lambda: put_in_place(settings, written), caplog)
    assert_silent(lambda: drop(settings, written), caplog)
    assert not any(canary in repr(written) + str(written) for canary in CANARIES)


@pytest.mark.parametrize(
    "value",
    [VALUE + "\0", VALUE + "\ud800", VALUE * MAX_SECRET_BYTES],
    ids=["NUL", "surrogate", "too large"],
)
def test_a_refused_value_is_not_repeated(
    settings: Settings, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    assert_silent(lambda: store(settings, SOURCE_A, FIELD, Secret(value)), caplog)
    assert_silent(lambda: store(settings, SOURCE_A, FIELD, VALUE), caplog)  # type: ignore[arg-type]
    bad_field = f"{FIELD}.x"
    assert_silent(lambda: store(settings, SOURCE_A, bad_field, Secret(VALUE)), caplog)


def test_a_directory_at_the_name_fails_silently(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    assert settings.source_secrets_dir is not None
    (settings.source_secrets_dir / NAME).mkdir()
    assert_silent(lambda: store(settings, SOURCE_A, FIELD, Secret(VALUE)), caplog)
    assert_silent(lambda: delete_all(settings, SOURCE_A), caplog)
    assert_silent(lambda: value_of(settings, SOURCE_A, FIELD), caplog)


@pytest.mark.parametrize("case", ["missing", "overlap", "loop", "nul"])
def test_an_unusable_directory_is_not_named(
    settings: Settings, caplog: pytest.LogCaptureFixture, tmp_path: Path, case: str
) -> None:
    (tmp_path / DIRECTORY / "loop").symlink_to("loop")
    (tmp_path / DIRECTORY / "overlap").symlink_to("secrets")
    directory = tmp_path / DIRECTORY / ("nul\0" if case == "nul" else case)
    changed = settings.model_copy(update={"source_secrets_dir": directory})
    assert_silent(lambda: store(changed, SOURCE_A, FIELD, Secret(VALUE)), caplog)
    assert_silent(lambda: stored_fields(changed, SOURCE_A), caplog)
    assert_silent(lambda: delete_all(changed, SOURCE_A), caplog)
    assert_silent(lambda: value_of(changed, SOURCE_A, FIELD), caplog)


@pytest.mark.parametrize("case", ["missing", "symlink", "not utf-8", "oversized"])
def test_a_failing_read_says_nothing(
    settings: Settings, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    assert settings.source_secrets_dir is not None
    target = settings.source_secrets_dir / NAME
    if case == "symlink":
        target.symlink_to(source_secret_name(SOURCE_B, FIELD))
    elif case == "not utf-8":
        target.write_bytes(VALUE.encode() + b"\xff")
    elif case == "oversized":
        target.write_text(VALUE * MAX_SECRET_BYTES)
    assert_silent(lambda: value_of(settings, SOURCE_A, FIELD), caplog)


def test_a_refused_name_is_not_repeated(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    foreign = source_secret_name(SOURCE_B, FIELD)
    reader = reader_of(settings, SOURCE_A, foreign)
    assert_silent(lambda: reader.read(foreign), caplog)
    assert_silent(lambda: reader._read(foreign), caplog)
    assert_silent(lambda: settings_secret(settings, foreign), caplog)
    with pytest.raises(SecretUnavailable):
        reader.read(foreign)


def test_a_success_logs_no_canary(settings: Settings, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        store(settings, SOURCE_A, FIELD, Secret(VALUE))
        assert stored_fields(settings, SOURCE_A) == {FIELD}
        assert value_of(settings, SOURCE_A, FIELD) == VALUE
        assert delete_all(settings, SOURCE_A) == 1
    assert len(caplog.records) == 2
    for record in caplog.records:
        said = JsonFormatter().format(record) + repr(vars(record))
        assert not any(canary in said for canary in CANARIES)
