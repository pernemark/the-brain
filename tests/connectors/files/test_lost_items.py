"""A known ``meta:`` item whose entry is no longer a regular file with one link is reported with
unknown evidence (``docs/work/M04-24.md`` criterion 11, decisions 4 and 5). Synthetic trees only.
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Literal

import pytest

from brain.connectors.files.backend import Entry
from brain.connectors.files.local_backend import LocalBackend
from brain.core.connector_api import KnownItem
from tests.connectors.files import support
from tests.connectors.files.support import Clock, Passes, file_id, write
from tests.connectors.files.walk_seam import unknown_state

pytestmark = pytest.mark.anyio
HOST = "share.test"


def _passes(root: Path, clock: Clock) -> Passes:
    return Passes(support.source_with(root, {"principal_host": HOST}, 100), clock)


@pytest.mark.parametrize("second", ["a", "z"], ids=["visited first", "visited last"])
async def test_only_the_known_path_is_reported(root: Path, clock: Clock, second: str) -> None:
    support.needs_known_evidence()
    ext = file_id(write(root, "m", b"x" * 200))
    run = _passes(root, clock)
    (first,) = await run.run()
    assert not unknown_state(root, first)
    os.link(root / "m", root / second)
    (found,) = await run.run()
    assert (found.kind, found.external_id, found.path) == ("changed", ext, "m")
    assert str(found.source_revision).startswith("meta:")
    assert unknown_state(root, found)
    assert await run.run() == []
    (root / second).unlink()
    (found,) = await run.run()
    assert (found.kind, found.path) == ("changed", "m")
    assert not unknown_state(root, found)


@pytest.mark.parametrize("changed", ["symlink", "special", "directory", "other volume"])
async def test_another_entry_under_the_known_id(
    root: Path,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    changed: Literal["symlink", "special", "directory", "other volume"],
) -> None:
    ext = file_id(write(root, "m", b"x" * 200))
    write(root, "keep")
    run = _passes(root, clock)
    await run.run()

    def seen(entry: Entry) -> Entry:
        if entry.name != "m":
            return entry
        if changed == "other volume":
            return replace(entry, same_volume=False)
        return replace(entry, kind=changed)

    listed, found_at = LocalBackend.list_directory, LocalBackend.stat_path

    async def list_directory(self: LocalBackend, path: tuple[str, ...]) -> tuple[Entry, ...]:
        return tuple(map(seen, await listed(self, path)))

    async def stat_path(self: LocalBackend, path: tuple[str, ...]) -> Entry:
        return seen(await found_at(self, path))

    monkeypatch.setattr(LocalBackend, "list_directory", list_directory)
    monkeypatch.setattr(LocalBackend, "stat_path", stat_path)
    if changed == "directory":  # the walk enters it, finds no directory and does not yield it

        async def only_the_root(self: LocalBackend, path: tuple[str, ...]) -> tuple[Entry, ...]:
            return () if path == ("m",) else await list_directory(self, path)

        monkeypatch.setattr(LocalBackend, "list_directory", only_the_root)
    (found,) = await run.run()
    if changed == "other volume":
        assert (found.kind, found.external_id) == ("deleted", ext)
        return
    assert (found.kind, found.external_id, found.path) == ("changed", ext, "m")
    assert unknown_state(root, found)
    assert await run.run() == []


async def test_a_file_with_content_is_deleted_as_before(root: Path, clock: Clock) -> None:
    ext = file_id(write(root, "f", b"small"))
    write(root, "keep")
    run = _passes(root, clock)
    await run.run()
    os.link(root / "f", root / "second")
    (found,) = await run.run()
    assert (found.kind, found.external_id) == ("deleted", ext)
    # Listed ``skipped`` by reconcile from then on, it is a ``meta:`` item.
    support.view_of(run.src).put(KnownItem(ext, "f", False, "meta:1:2:3", "reconcile:1:added"))
    (found,) = await run.run()
    assert (found.kind, found.path) == ("changed", "f")
    assert unknown_state(root, found)
