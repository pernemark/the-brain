"""Kinds after the first pass (``docs/work/M04-8.md`` criterion 1, decision 2).

Over a real temporary directory; the source's known-items view is fed by the connector's own
reported changes (``support.Passes``). Every tree is synthetic.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from brain.connectors.files import key_calc
from brain.core.connector_api import Change, KnownItem
from tests.connectors.files import support
from tests.connectors.files.support import Clock, Passes, file_id, write

pytestmark = pytest.mark.anyio
HOST = "share.test"


def _passes(root: Path, clock: Clock, **extra: object) -> Passes:
    return Passes(support.source_with(root, {"principal_host": HOST, **extra}), clock)


def _kinds(found: list[Change]) -> list[tuple[str, str | None, str]]:
    return sorted((c.kind, c.path, c.external_id) for c in found)


async def test_a_first_pass_adds_every_file_and_an_unchanged_file_is_not_reported(
    root: Path, clock: Clock
) -> None:
    for name in ("a.txt", "d/b.txt", "d/e/c.txt"):
        write(root, name)
    passes = _passes(root, clock)
    first = await passes.run()
    assert {(c.kind, c.path) for c in first} == {
        ("added", "a.txt"),
        ("added", "d/b.txt"),
        ("added", "d/e/c.txt"),
    }
    for _ in range(3):
        assert await passes.run() == []


async def test_a_new_file_after_the_first_pass_is_added(root: Path, clock: Clock) -> None:
    write(root, "a.txt")
    passes = _passes(root, clock)
    await passes.run()
    write(root, "d/new.txt", b"new")
    found = await passes.run()
    assert _kinds(found) == [("added", "d/new.txt", file_id(root / "d" / "new.txt"))]


async def test_a_content_change_is_changed_with_a_new_revision(root: Path, clock: Clock) -> None:
    write(root, "a.txt", b"one")
    write(root, "b.txt", b"other")
    passes = _passes(root, clock)
    (before,) = [c for c in await passes.run() if c.path == "a.txt"]
    write(root, "a.txt", b"two")
    (after,) = await passes.run()
    assert (after.kind, after.path, after.external_id) == ("changed", "a.txt", before.external_id)
    assert after.source_revision != before.source_revision
    assert after.change_key != before.change_key


async def test_renames_and_moves_are_renamed_with_the_new_path(root: Path, clock: Clock) -> None:
    for name in ("d/a.txt", "d/b.txt", "top/x/one.txt", "top/x/y/two.txt", "other/c.txt"):
        write(root, name, name.encode())
    passes = _passes(root, clock)
    first = {c.path: c for c in await passes.run()}

    os.rename(root / "d" / "a.txt", root / "d" / "renamed.txt")  # within its directory
    os.rename(root / "d" / "b.txt", root / "other" / "b.txt")  # to another directory
    os.rename(root / "top" / "x", root / "top" / "z")  # a directory above two files
    found = await passes.run()
    assert _kinds(found) == sorted(
        [
            ("renamed", "d/renamed.txt", first["d/a.txt"].external_id),
            ("renamed", "other/b.txt", first["d/b.txt"].external_id),
            ("renamed", "top/z/one.txt", first["top/x/one.txt"].external_id),
            ("renamed", "top/z/y/two.txt", first["top/x/y/two.txt"].external_id),
        ]
    )
    for change in found:
        assert change.source_revision == next(
            c.source_revision for c in first.values() if c.external_id == change.external_id
        )
    assert await passes.run() == []


async def test_a_file_replaced_at_its_path_is_deleted_and_added(root: Path, clock: Clock) -> None:
    write(root, "a.txt", b"old")
    passes = _passes(root, clock)
    (old,) = await passes.run()
    # The new file exists before the old one goes, so it has another id.
    write(root, "tmp", b"new")
    os.unlink(root / "a.txt")
    os.rename(root / "tmp", root / "a.txt")
    new_id = file_id(root / "a.txt")
    assert new_id != old.external_id
    found = await passes.run()
    assert _kinds(found) == sorted([("added", "a.txt", new_id), ("deleted", None, old.external_id)])


async def test_a_file_whose_known_item_is_deleted_is_added(root: Path, clock: Clock) -> None:
    write(root, "a.txt")
    passes = _passes(root, clock)
    (first,) = await passes.run()
    view = support.view_of(passes.src)
    deletion = key_calc.deletion_key(first.external_id, first.change_key)
    view.put(KnownItem(first.external_id, "a.txt", True, first.source_revision, deletion))
    (again,) = await passes.run()
    assert (again.kind, again.path) == ("added", "a.txt")
    assert again.change_key not in {first.change_key, deletion}
    assert await passes.run() == []
