"""A seam over the local backend for the tests of an incomplete walk (``docs/work/M04-24.md``).

:class:`Seam` knows whether a call comes from the sweep (``sweep.sweep_page``) or from anything
before it, runs an action just before a directory is listed or just before a pass's sweep starts,
refuses chosen calls with a backend error, and counts the calls. Synthetic trees only.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import backend, key_calc, passes, sweep
from brain.connectors.files.backend import BackendError, Entry, FileRead, ItemAccess
from brain.connectors.files.local_backend import LocalBackend
from brain.core.connector_api import Change
from tests.connectors.files.support import file_id, umask_zero, write

Names = tuple[str, ...]
Refused = dict[Names, type[BackendError]]
LIMIT = 6  # entries of a directory, once ``small_directories`` lowered the bound


def small_directories(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend, "MAX_DIRECTORY_ENTRIES", LIMIT)


def fill(directory: Path) -> None:
    """Past the entry limit, with entries that are no items."""
    for index in range(LIMIT + 1):
        (directory / f"zz-{index}").mkdir()


def empty(directory: Path) -> None:
    for index in range(LIMIT + 1):
        (directory / f"zz-{index}").rmdir()


def tree(root: Path, *names: str) -> dict[str, str]:
    """Synthetic files readable by everyone; each one's external id by its name."""
    with umask_zero():
        for name in names:
            path = write(root, name, name.encode())
            path.chmod(0o644)
            for parent in path.relative_to(root).parents:
                (root / parent).chmod(0o755)
    return {name: file_id(root / name) for name in names}


def unknown_state(root: Path, change: Change) -> bool:
    """Whether the change's state holds no evidence (unknown or unread, for the file as it is)."""
    assert change.path is not None
    assert change.source_revision is not None
    ctime = (root / change.path).lstat().st_ctime_ns
    parts = (change.external_id, change.path, change.source_revision, ctime)
    return key_calc.state_of(change.change_key) in (
        key_calc.state_digest(*parts, None),
        key_calc.unread_digest(*parts),
    )


class Seam:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sweeping = False
        self.running = False  # inside ``changes``
        self.only_changes = False  # refuse nothing outside it (the engine's own reads succeed)
        self.before_sweep: list[Callable[[], object]] = []  # each runs once
        self.before_list: dict[Names, Callable[[], object]] = {}  # each runs once
        self.walk_lists: Refused = {}
        self.sweep_lists: Refused = {}
        self.walk_reads: Refused = {}
        self.sweep_reads: Refused = {}
        self.walk_access: Refused = {}
        self.sweep_access: Refused = {}
        self.pages: list[list[Names]] = []  # the directories listed in each sweep page
        self.swept: list[str] = []  # the reads and access reads of the sweep
        self._listing(monkeypatch)
        self._files(monkeypatch)
        self._sweep(monkeypatch)
        self._changes(monkeypatch)

    def _refuse(self, path: Names, walk: Refused, swept: Refused) -> None:
        if self.only_changes and not self.running:
            return
        failure = (swept if self.sweeping else walk).get(path)
        if failure is not None:
            raise failure()

    def _listing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        listed = LocalBackend.list_directory

        async def list_directory(share: LocalBackend, path: Names) -> tuple[Entry, ...]:
            if self.sweeping:
                self.pages[-1].append(path)
            action = self.before_list.pop(path, None)
            if action is not None:
                action()
            self._refuse(path, self.walk_lists, self.sweep_lists)
            return await listed(share, path)

        monkeypatch.setattr(LocalBackend, "list_directory", list_directory)

    def _files(self, monkeypatch: pytest.MonkeyPatch) -> None:
        read, access = LocalBackend.read_file, LocalBackend.access

        async def read_file(share: LocalBackend, path: Names, number: int, limit: int) -> FileRead:
            if self.sweeping:
                self.swept.append("read")
            self._refuse(path, self.walk_reads, self.sweep_reads)
            return await read(share, path, number, limit)

        async def read_access(share: LocalBackend, path: Names, number: int) -> ItemAccess:
            if self.sweeping:
                self.swept.append("access")
            self._refuse(path, self.walk_access, self.sweep_access)
            return await access(share, path, number)

        monkeypatch.setattr(LocalBackend, "read_file", read_file)
        monkeypatch.setattr(LocalBackend, "access", read_access)

    def _sweep(self, monkeypatch: pytest.MonkeyPatch) -> None:
        page = sweep.sweep_page

        async def sweep_page(*args: Any) -> Any:
            while self.before_sweep:
                self.before_sweep.pop(0)()
            self.sweeping = True
            self.pages.append([])
            try:
                return await page(*args)
            finally:
                self.sweeping = False

        monkeypatch.setattr(sweep, "sweep_page", sweep_page)

    def _changes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        changes = passes.changes

        async def running(*args: Any) -> Any:
            self.running = True
            try:
                return await changes(*args)
            finally:
                self.running = False

        monkeypatch.setattr(passes, "changes", running)
