"""The ``BRAIN_GIT_*`` settings and the ``git`` version check (M05-7 criterion 11).

Every rejected value holds a canary where it can; the error text never repeats it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from brain.config import Settings
from brain.core.connector_errors import MirrorFailed
from brain.core.git_calls import GitCall, GitResult
from brain.core.git_mirror import build_store, no_mirrors, open_for_read
from brain.core.git_trace_policy import version_of, version_ok
from tests.core.git_support import SOURCE, RecordingRunner, subcommand

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-SETTING"


def _refused(values: dict[str, Any]) -> str:
    with pytest.raises(ValidationError) as info:
        Settings.model_validate(values)
    text = str(info.value)
    assert CANARY not in text
    return text


def test_defaults() -> None:
    settings = Settings()
    assert settings.git_mirror_dir is None
    assert settings.git_binary == Path("/usr/bin/git")
    assert settings.git_timeout_seconds == 900
    assert settings.git_lock_timeout_seconds == 60
    assert settings.git_max_mirror_bytes == 4 * 1024**3
    assert settings.git_max_processes == 2


@pytest.mark.parametrize(
    ("name", "good", "bad"),
    [
        ("git_timeout_seconds", [0.1, 7200], [0, -1, 7200.5]),
        ("git_lock_timeout_seconds", [0.1, 600], [0, 600.5]),
        ("git_max_mirror_bytes", [1024**2, 1024**4], [1024**2 - 1, 1024**4 + 1, 0]),
        ("git_max_processes", [1, 16], [0, 17]),
    ],
)
def test_number_bounds(name: str, good: list[float], bad: list[float]) -> None:
    for value in good:
        assert getattr(Settings.model_validate({name: value}), name) == value
    refused: list[object] = [*bad, True, False, f"{CANARY}"]
    for wrong in refused:
        assert name in _refused({name: wrong})


def test_paths() -> None:
    settings = Settings.model_validate({"git_mirror_dir": "/var/tmp/m", "git_binary": "/opt/g"})
    assert settings.git_mirror_dir == Path("/var/tmp/m")
    assert settings.git_binary == Path("/opt/g")
    for name in ("git_mirror_dir", "git_binary"):
        assert name in _refused({name: f"relative/{CANARY}"})
        assert name in _refused({name: f"{CANARY}"})
    # Never looked up in PATH: a bare name is refused.
    assert "git_binary" in _refused({"git_binary": "git"})


def test_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_GIT_MIRROR_DIR", "/var/tmp/mirrors")
    monkeypatch.setenv("BRAIN_GIT_MAX_PROCESSES", "3")
    settings = Settings()
    assert settings.git_mirror_dir == Path("/var/tmp/mirrors")
    assert settings.git_max_processes == 3
    monkeypatch.setenv("BRAIN_GIT_MAX_PROCESSES", CANARY)
    with pytest.raises(ValidationError) as info:
        Settings()
    assert CANARY not in str(info.value)


def test_version_parsing() -> None:
    assert version_of(b"git version 2.39.5\n") == (2, 39, 5)
    assert version_ok(b"git version 2.39.5\n")
    assert version_ok(b"git version 2.37.0\n")
    assert version_ok(b"git version 2.43.0.windows.1\n")
    assert not version_ok(b"git version 2.36.9\n")
    for bad in (
        b"",
        b"git version 2.39\n",
        b"git version 2.39.5",
        b"version 2.39.5\n",
        b"git version 2.39.5\nmore\n",
        b"git version x.y.z\n",
        b"git version 99999.0.0\n",
    ):
        assert not version_ok(bad)


def _answering(version: bytes) -> RecordingRunner:
    async def answer(call: GitCall) -> GitResult:
        assert subcommand(call) == "version"
        return GitResult(0, version, False, ("mirror", "git"))

    return RecordingRunner(answer=answer)


async def test_old_git_refused(tmp_path: Path) -> None:
    root = tmp_path / "mirrors"
    root.mkdir()
    settings = Settings.model_validate(
        {"git_mirror_dir": str(root), "git_binary": str(tmp_path / "old-git")}
    )
    runner = _answering(b"git version 2.36.9\n")
    store = build_store(settings, SOURCE, _no_remote(), runner)
    with pytest.raises(MirrorFailed) as info:
        await store.open("r1")
    assert info.value.reason == "unavailable"
    runner = _answering(b"git version 2.39.5\n")
    settings = Settings.model_validate(
        {"git_mirror_dir": str(root), "git_binary": str(tmp_path / "new-git")}
    )
    store = build_store(settings, SOURCE, _no_remote(), runner)
    assert await store.open("r1") is None
    assert runner.subcommands() == ["version"]
    assert await store.open("r1") is None
    assert runner.subcommands() == ["version"]  # checked once per binary and process


async def test_unset_root_is_unavailable(tmp_path: Path) -> None:
    store = build_store(Settings(), SOURCE, _no_remote())
    assert not store.available
    for call in (
        store.open("r1"),
        store.remove("r1"),
        store.sync("r1", "https://git.test/x", branches=["main"]),
    ):
        with pytest.raises(MirrorFailed) as info:
            await call
        assert info.value.reason == "unavailable"
    with pytest.raises(MirrorFailed):
        await open_for_read(Settings(), SOURCE, "r1")
    with pytest.raises(MirrorFailed):
        await no_mirrors(SOURCE).open("r1")
    assert list(tmp_path.iterdir()) == []


def _no_remote() -> Any:
    from brain.core.git_mirror import _NoRemote

    return _NoRemote()
