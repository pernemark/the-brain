"""``BRAIN_SOURCE_SECRETS_DIR`` at start-up (M13-2 criterion 9, decision 10)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from brain.config import Settings


def configure(monkeypatch: pytest.MonkeyPatch, secrets_dir: str, source_dir: str) -> Settings:
    monkeypatch.setenv("BRAIN_SECRETS_DIR", secrets_dir)
    monkeypatch.setenv("BRAIN_SOURCE_SECRETS_DIR", source_dir)
    return Settings()


def test_it_is_unset_by_default_and_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BRAIN_SOURCE_SECRETS_DIR", raising=False)
    assert Settings().source_secrets_dir is None
    settings = configure(monkeypatch, "/run/secrets", "/var/lib/entered-canary")
    assert settings.source_secrets_dir == Path("/var/lib/entered-canary")
    assert "entered-canary" not in repr(settings)
    assert "entered-canary" not in str(settings)


@pytest.mark.parametrize(
    ("secrets_dir", "source_dir"),
    [
        ("/run/secrets", "entered-canary"),
        ("/run/secrets", ""),
        ("/run/secrets", "./entered-canary"),
        ("/run/canary", "/run/canary"),
        ("/run/canary", "/run/canary/"),
        ("/run/canary", "//run/canary"),
        ("//run/canary", "/run/canary"),
        ("/run/canary", "/run/canary/entered"),
        ("/run/canary/secrets", "/run/canary"),
        ("/run/canary", "/"),
        ("/run/canary", "/run/x/../canary"),
        ("/run/canary", "/run/x/../canary/entered"),
        ("/run/canary/x/../secrets", "/run/canary/y/.."),
    ],
)
def test_a_relative_or_overlapping_directory_is_refused(
    monkeypatch: pytest.MonkeyPatch, secrets_dir: str, source_dir: str
) -> None:
    with pytest.raises(ValidationError) as info:
        configure(monkeypatch, secrets_dir, source_dir)
    assert "canary" not in str(info.value)


def test_a_relative_secrets_dir_is_compared_from_the_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValidationError):
        configure(monkeypatch, "secrets", str(tmp_path / "secrets"))


@pytest.mark.parametrize("source_dir", ["/run/entered", "/run/secrets-entered", "/var/entered"])
def test_directories_that_are_apart_are_accepted(
    monkeypatch: pytest.MonkeyPatch, source_dir: str
) -> None:
    assert configure(monkeypatch, "/run/secrets", source_dir).source_secrets_dir == Path(source_dir)
