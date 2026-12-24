"""Deletions in the sweep (``docs/work/M04-8.md`` criterion 2, decision 3).

Race hooks wrap the local backend's ``list_directory`` and run an action just before one chosen
directory is listed (deterministic, as M04-6's hooks around ``local_read``). Synthetic trees only.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from brain.connectors.files import passes as passes_module
from brain.connectors.files.backend import BackendFailure, Entry
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.local_backend import LocalBackend
from brain.core.connector_api import Change, KnownItem
from tests.connectors.files import support
from tests.connectors.files.support import Clock, Passes, file_id, write

pytestmark = pytest.mark.anyio
SHA = "sha256:" + "0" * 64


def _deleted(found: list[Change]) -> set[str]:
    assert all(c.path is None and c.source_revision is None for c in found if c.kind == "deleted")
    return {c.external_id for c in found if c.kind == "deleted"}


def _before_listing(
    monkeypatch: pytest.MonkeyPatch, path: tuple[str, ...], action: Callable[[], None]
) -> list[int]:
    """Run ``action`` once, just before the walk lists ``path``; the list counts the runs."""
    original = LocalBackend.list_directory
    runs: list[int] = []

    async def hooked(self: LocalBackend, listed: tuple[str, ...]) -> tuple[Entry, ...]:
        if listed == path and not runs:
            runs.append(1)
            action()
        return await original(self, listed)

    monkeypatch.setattr(LocalBackend, "list_directory", hooked)
    return runs


async def test_what_the_sweep_deletes(root: Path, outside: Path, clock: Clock) -> None:
    names = [
        "gone.txt",
        "dir/one.txt",
        "dir/sub/two.txt",
        "to-dir.txt",
        "to-link.txt",
        "to-fifo.txt",
        "linked.txt",
        "out.txt",
        "kept.txt",
    ]
    for name in names:
        write(root, name, name.encode())
    passes = Passes(support.source(root), clock)
    ids = {c.path: c.external_id for c in await passes.run()}
    assert set(ids) == set(names)

    os.unlink(root / "gone.txt")
    for name in ("dir/sub/two.txt", "dir/one.txt"):
        os.unlink(root / name)
    os.rmdir(root / "dir" / "sub")
    os.rmdir(root / "dir")
    replacements: tuple[tuple[str, Callable[[Path], None]], ...] = (
        ("to-dir.txt", os.mkdir),
        ("to-link.txt", lambda p: os.symlink("kept.txt", p)),
        ("to-fifo.txt", os.mkfifo),
    )
    for name, replace in replacements:
        os.unlink(root / name)
        replace(root / name)
    os.link(root / "linked.txt", outside / "second-name")
    os.rename(root / "out.txt", outside / "out.txt")

    found = await passes.run()
    assert [c.kind for c in found] == ["deleted"] * len(found)
    assert _deleted(found) == {ids[n] for n in names if n != "kept.txt"}
    assert await passes.run() == []


async def test_a_move_the_walk_saw_first_is_not_deleted(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Moved from ``z/`` to ``b/`` just before the walk lists ``b``: the walk reports it
    ``renamed`` at ``b/f.txt``, so the sweep finds it at its known path."""
    write(root, "z/f.txt", b"moving")
    write(root, "b/keep.txt", b"keep")
    passes = Passes(support.source(root), clock)
    await passes.run()
    moved_id = file_id(root / "z" / "f.txt")
    runs = _before_listing(
        monkeypatch, ("b",), lambda: os.rename(root / "z" / "f.txt", root / "b" / "f.txt")
    )
    found = await passes.run(guard=False)
    assert runs == [1]
    assert [(c.kind, c.path, c.external_id) for c in found] == [("renamed", "b/f.txt", moved_id)]


async def test_a_move_after_the_walk_passed_its_target(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Moved from ``z/`` to ``a/`` while the walk lists ``m`` (``a`` done, ``z`` to come): the walk
    never sees it, the sweep deletes it, the next pass adds it again (fail closed)."""
    write(root, "z/f.txt", b"moving")
    write(root, "a/keep.txt", b"keep")
    write(root, "m/keep.txt", b"keep")
    passes = Passes(support.source(root), clock)
    await passes.run()
    moved_id = file_id(root / "z" / "f.txt")
    runs = _before_listing(
        monkeypatch, ("m",), lambda: os.rename(root / "z" / "f.txt", root / "a" / "f.txt")
    )
    found = await passes.run(guard=False)
    assert runs == [1]
    assert [(c.kind, c.external_id) for c in found] == [("deleted", moved_id)]
    again = await passes.run()
    assert [(c.kind, c.path, c.external_id) for c in again] == [("added", "a/f.txt", moved_id)]


async def test_the_file_id_check(root: Path, clock: Clock) -> None:
    """A known item whose path now holds another file is deleted; the file there is added."""
    write(root, "a.txt")
    src = support.source(root)
    view = support.view_of(src)
    other = "fid:1" if file_id(root / "a.txt") != "fid:1" else "fid:2"
    view.put(KnownItem(other, "a.txt", False, SHA, None))
    passes = Passes(src, clock)
    found = await passes.run()
    assert sorted((c.kind, c.external_id) for c in found) == [
        ("added", file_id(root / "a.txt")),
        ("deleted", other),
    ]


@pytest.mark.parametrize(
    ("item_id", "path"),
    [
        ("x:1", "a.txt"),  # an id this connector never writes
        ("fid:01", "a.txt"),
        ("FID", "a.txt"),
    ],
)
async def test_a_known_item_it_could_not_have_written_is_deleted(
    root: Path, clock: Clock, item_id: str, path: str
) -> None:
    write(root, "a.txt")
    src = support.source(root)
    support.view_of(src).put(KnownItem(item_id, path, False, SHA, None))
    found = await Passes(src, clock).run()
    assert ("deleted", item_id) in [(c.kind, c.external_id) for c in found]


async def test_an_item_listed_skipped_stays_while_its_id_is_at_its_path(
    root: Path, clock: Clock
) -> None:
    """A ``meta:`` item (``discover`` listed it ``skipped``) whose entry is a directory or has two
    links is kept, as reconcile keeps it, and reported once with unknown evidence
    (``docs/work/M04-24.md`` decision 4); with another id at its path it is deleted."""
    os.mkdir(root / "dir")
    write(root, "two-links")
    os.link(root / "two-links", root / "second")
    src = support.source(root)
    view = support.view_of(src)
    for name in ("dir", "two-links"):
        view.put(KnownItem(file_id(root / name), name, False, "meta:1:2:3", None))
    view.put(KnownItem("fid:1", "second", False, "meta:1:2:3", None))
    passes = Passes(src, clock)
    found = await passes.run()
    assert sorted((c.kind, c.external_id) for c in found) == [
        *sorted(("changed", file_id(root / name)) for name in ("dir", "two-links")),
        ("deleted", "fid:1"),
    ]
    assert await passes.run() == []


async def test_a_backend_failure_in_the_sweep_fails_the_call(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "a.txt")
    passes = Passes(support.source(root), clock)
    await passes.run()

    async def failing(self: LocalBackend, path: tuple[str, ...]) -> Entry:
        raise BackendFailure

    monkeypatch.setattr(LocalBackend, "stat_path", failing)
    with pytest.raises(ListingFailed) as raised:
        await passes.run(guard=False)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


async def test_sweep_pages(root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """``page_size`` deletions or the visit budget end a sweep page; every deletion is found."""
    for index in range(7):
        write(root, f"f{index}.txt")
    passes = Passes(support.source(root, page_size=2), clock)
    ids = {c.external_id for c in await passes.run()}
    write(root, "kept/x.txt")  # the root is not empty (the guard)
    ids_kept = {c.external_id for c in await passes.run()}
    assert len(ids_kept) == 1
    for index in range(7):
        os.unlink(root / f"f{index}.txt")
    for budget in (1, 3, 5000):
        monkeypatch.setattr(passes_module, "VISIT_BUDGET", budget)
        src = support.with_view(passes.src)
        view = support.view_of(src)
        for item in support.view_of(passes.src).items().values():
            view.put(item)
        found, starts, _ = await support.full_pass(src)
        assert _deleted(found) == ids
        assert len(starts) >= 4
