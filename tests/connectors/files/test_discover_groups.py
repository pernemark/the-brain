"""How ``discover`` takes the visits of its walk in groups (``docs/work/M12-71.md`` criterion 7):
their bounds by entries and by listed size, and that one file's content at most is held. On the
local backend, whose group does nothing. Synthetic trees only.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import passes
from brain.connectors.files.backend import FileRead
from brain.connectors.files.local_backend import LocalBackend
from tests.connectors.files import support
from tests.connectors.files.support import write

pytestmark = pytest.mark.anyio


class Content(bytes):
    """What a read gave, counted while something holds it."""

    held = 0

    def __new__(cls, value: bytes) -> Content:
        Content.held += 1
        return super().__new__(cls, value)

    def __del__(self) -> None:
        Content.held -= 1


class Groups:
    """The files read in each group, and the most contents held when a read begins."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.read: list[list[str]] = []
        self.outside: list[str] = []
        self.held = 0
        self._open = False
        Content.held = 0
        begin, end, read = (
            LocalBackend.begin_group,
            LocalBackend.end_group,
            LocalBackend.read_file,
        )

        async def begin_group(share: LocalBackend) -> None:
            assert not self._open
            self._open = True
            self.read.append([])
            await begin(share)

        async def end_group(share: LocalBackend, confirm: bool = True) -> bool:
            self._open = False
            return await end(share, confirm)

        async def read_file(share: LocalBackend, path: Any, number: int, limit: int) -> FileRead:
            self.held = max(self.held, Content.held)
            (self.read[-1] if self._open else self.outside).append("/".join(path))
            found = await read(share, path, number, limit)
            return FileRead(Content(found.content), found.entry)

        monkeypatch.setattr(LocalBackend, "begin_group", begin_group)
        monkeypatch.setattr(LocalBackend, "end_group", end_group)
        monkeypatch.setattr(LocalBackend, "read_file", read_file)


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch) -> Groups:
    return Groups(monkeypatch)


async def test_251_entries_are_two_groups(root: Path, groups: Groups) -> None:
    names = [f"f{number:03}" for number in range(251)]
    for name in names:
        write(root, name)
    result = await support.discover(support.source(root), guard=False)
    assert [item.ref.path for item in result.items] == names
    assert groups.read == [names[:250], names[250:]]
    assert groups.outside == []
    assert (groups.held, Content.held) == (0, 0)


async def test_entries_that_are_not_read_count_too(root: Path, groups: Groups) -> None:
    for number in range(249):
        (root / f"d{number:03}").mkdir()
    for name in ("x", "y", "z"):
        write(root, name)
    await support.discover(support.source(root), guard=False)
    assert groups.read == [["x"], ["y", "z"]]


async def test_the_listed_sizes_end_a_group(
    root: Path, groups: Groups, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The budget is that of a page, in ``passes``. A group ends when it is reached, so the empty
    file is in the next one, and before a file that would pass it. What is not read does not
    count: a file over the limit, a hard link, a file whose link does not fit."""
    monkeypatch.setattr(passes, "HASH_BUDGET", 20)
    sizes = {"a": 10, "b": 10, "b0": 0, "c": 5, "d": 25, "e": 5, "f": 20, "g": 5, "h": 19, "i": 1}
    sizes["z"] = 1
    for name, size in sizes.items():
        write(root, name, b"x" * size)
    write(root, "c1-over-the-limit", b"x" * 31)
    write(root, "e1-two-links", b"x" * 30)
    os.link(root / "e1-two-links", root / "e2-two-links")
    long_name = "\u00e9" * 127  # its link does not fit
    write(root, f"e3/{long_name}/{long_name}/{long_name}", b"x" * 30)
    result = await support.discover(support.source(root, limit=30), guard=False)
    assert len(result.items) == len(sizes) + 3
    assert groups.read == [
        ["a", "b"],
        ["b0", "c"],
        ["d"],
        ["e"],
        ["f"],
        ["g"],
        ["h", "i"],
        ["z"],
    ]
    assert groups.outside == []
    assert groups.held == 0


async def test_a_page_still_ends_by_the_same_budget(
    root: Path, groups: Groups, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(passes, "HASH_BUDGET", 20)
    for name in ("a", "b", "c"):
        write(root, name, b"x" * 10)
    batch = await support.changes(support.source(root), None, guard=False)
    assert groups.read == [["a", "b"]]
    assert not batch.complete
