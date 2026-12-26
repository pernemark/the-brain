"""The two secret directories of the M13-2 tests, on the real filesystem. Synthetic values only."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.config import Settings
from brain.core.secret_refs import SecretReader, file_secret_reader
from brain.core.source_secret_names_policy import source_secret_name

SOURCE_A = UUID("0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
SOURCE_B = UUID("ffeeddcc-bbaa-4998-8776-655443322110")


def two_directories(base: Path) -> Settings:
    """Settings with an existing ``secrets_dir`` and ``source_secrets_dir`` under ``base``."""
    (base / "secrets").mkdir(mode=0o700)
    (base / "entered").mkdir(mode=0o750)
    return Settings(secrets_dir=base / "secrets", source_secrets_dir=base / "entered")


def entered(settings: Settings, source_id: UUID, field: str) -> Path:
    """The file of a field."""
    assert settings.source_secrets_dir is not None
    return settings.source_secrets_dir / source_secret_name(source_id, field)


def reader_of(settings: Settings, source_id: UUID, *names: str) -> SecretReader:
    return file_secret_reader(settings, source_id=source_id, bound=frozenset(names))


def time_of(settings: Settings, source_id: UUID, field: str) -> int:
    """The time of the file in nanoseconds, as the file system has it."""
    return os.stat(entered(settings, source_id, field)).st_mtime_ns


def value_of(settings: Settings, source_id: UUID, field: str) -> str:
    """What the engine's reader gives for a bound entered credential."""
    name = source_secret_name(source_id, field)
    return reader_of(settings, source_id, name).read(name).reveal()


def temporaries(settings: Settings) -> list[str]:
    assert settings.source_secrets_dir is not None
    return [name for name in os.listdir(settings.source_secrets_dir) if name.startswith(".")]


def record_filesystem_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The name of every ``os`` call that takes a path, from now to ``monkeypatch.undo()``."""
    calls: list[str] = []

    def spy(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def called(*args: Any, **kwargs: Any) -> Any:
            calls.append(name)
            return real(*args, **kwargs)

        return called

    for name in ("open", "stat", "lstat", "listdir", "scandir", "readlink"):
        monkeypatch.setattr(os, name, spy(name, getattr(os, name)))
    monkeypatch.setattr(Path, "resolve", spy("resolve", Path.resolve))
    return calls
