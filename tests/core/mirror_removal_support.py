"""The deletion of a Git mirror, held in its thread (M13-22). Synthetic files."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import pytest

from brain.config import Settings
from brain.core import git_mirror
from brain.core.connector_errors import MirrorFailed
from brain.core.git_location import remove_tree
from brain.core.git_mirror import MirrorStore, store_for_purge

BOUND = 60.0


class HeldRemoval:
    """The deletion of the first mirror, held in its thread before anything of it is gone."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reached, self.go = threading.Event(), threading.Event()
        self.error: OSError | None = None
        self.threads: list[threading.Thread] = []
        monkeypatch.setattr(git_mirror, "remove_tree", self)

    def __call__(self, path: Path) -> None:
        self.threads.append(threading.current_thread())
        self.reached.set()
        if self.threads[-1] is not threading.main_thread():  # else nobody could let it go on
            assert self.go.wait(10 * BOUND)  # the test lets it go also when it fails
        if self.error is not None:
            raise self.error
        remove_tree(path)

    @contextlib.asynccontextmanager
    async def let_go_at_the_end(self) -> AsyncIterator[None]:
        """Also when the test goes wrong: else whoever waits for the thread waits with it."""
        try:
            yield
        finally:
            self.go.set()


def mirror_of(root: Path, source: UUID, key: str) -> Path:
    """A mirror with one file; its folder."""
    objects = root / str(source) / f"{key}.git" / "objects"
    objects.mkdir(parents=True)
    (objects / "pack").write_bytes(b"synthetic")
    return objects.parent


def impatient(root: Path, source: UUID) -> MirrorStore:
    """One that does not wait for a lock."""
    settings = Settings.model_validate({"git_mirror_dir": root, "git_lock_timeout_seconds": 1})
    made = store_for_purge(settings, source)
    assert made._context is not None
    object.__setattr__(made._context, "lock_timeout", 0)
    return made


async def lock_taken(root: Path, source: UUID, key: str) -> bool:
    """Whether another purge finds the lock of the mirror taken."""
    try:
        async with impatient(root, source)._ready().location.lock(key, 0):
            return False
    except MirrorFailed as error:
        if error.reason != "busy":
            raise
        return True
