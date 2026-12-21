"""``changes``: passes, cursor and pages (``docs/work/M04-6.md`` criterion 9, decisions 6, 7, 11;
``docs/work/M04-7.md`` criterion 8: a change of a file's own permissions gives a new change key).

The backend clock is the ``clock`` fixture: a pass's ``since`` is set past every ``ctime`` the
setup made, and later changes are made after :func:`support.settle`, so the kernel's coarse
timestamps never decide a result.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from brain.connectors.files import local_backend, passes
from brain.core.connector_api import Change, Checkpoint
from tests.connectors.files import support
from tests.connectors.files.acl_support import acl, acl_supported, set_acl
from tests.connectors.files.support import MARGIN, Clock, file_id, is_root, settle, write

pytestmark = pytest.mark.anyio


def _tree(root: Path) -> None:
    for name in ("a.txt", "b/c.txt", "b/d/e.txt", "b/d/f.txt", "g/h.txt", "i.txt", "j/k/l/m.txt"):
        write(root, name, name.encode())
    os.symlink("a.txt", root / "b" / "link")
    os.mkfifo(root / "g" / "pipe")
    write(root, "big.bin", b"x" * 200)


def _keys(changes: list[Change]) -> set[tuple[str, str | None, str | None, str]]:
    return {(c.external_id, c.path, c.source_revision, c.change_key) for c in changes}


def _touch(path: Path) -> None:
    os.utime(path)


def _chmod(path: Path) -> None:
    os.chmod(path, 0o600)


async def _pass_after(src: object, clock: Clock, checkpoint: Checkpoint | None) -> list[Change]:
    """One complete pass whose start is now, after letting timestamps settle."""
    clock.value = settle() + MARGIN
    found, _, _ = await support.full_pass(src, checkpoint)  # type: ignore[arg-type]
    return found


async def test_paging_gives_the_same_changes(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tree(root)
    clock.value = settle()
    unbounded, _, final = await support.full_pass(support.source(root, limit=100, page_size=1000))
    assert len(unbounded) == 8
    assert {c.kind for c in unbounded} == {"added"}
    for budget in (1, 2, 5000):
        monkeypatch.setattr(passes, "VISIT_BUDGET", budget)
        for page_size in (1, 2, 3, 100):
            src = support.source(root, limit=100, page_size=page_size)
            found, starts, last = await support.full_pass(src)
            assert len(found) == len(unbounded)
            assert _keys(found) == _keys(unbounded)
            assert last == final
            assert len(starts) >= (8 // page_size if budget == 5000 else 2)


async def test_a_replayed_checkpoint_gives_the_same_changes(root: Path, clock: Clock) -> None:
    _tree(root)
    clock.value = settle()
    src = support.source(root, page_size=2)
    first, starts, _ = await support.full_pass(src)
    assert len(starts) > 2
    replayed: list[Change] = list((await support.changes(src, None)).changes)
    for checkpoint in starts:
        batch = await support.changes(src, checkpoint)
        again = await support.changes(src, checkpoint)
        assert batch == again
        replayed.extend(batch.changes)
    # The first page twice (from None and from nothing), then every other page once.
    assert _keys(replayed) == _keys(first)


async def test_second_passes(root: Path, outside: Path, clock: Clock) -> None:
    _tree(root)
    src = support.source(root, limit=100)
    clock.value = settle() + MARGIN
    first, _, done = await support.full_pass(src)
    by_path = {c.path: c for c in first}
    # Nothing changed: nothing reported.
    clock.value += 1
    assert (await support.full_pass(src, done))[0] == []

    # A file written in place: exactly that file, a new revision and key, kind changed.
    write(root, "b/d/e.txt", b"rewritten")
    (changed,) = await _pass_after(src, clock, done)
    assert (changed.kind, changed.path) == ("changed", "b/d/e.txt")
    assert changed.external_id == by_path["b/d/e.txt"].external_id
    assert changed.source_revision != by_path["b/d/e.txt"].source_revision
    assert changed.change_key != by_path["b/d/e.txt"].change_key
    done = Checkpoint(f"fs1;{clock.value - MARGIN};-;")

    # touch and chmod: the same revision, a new key.
    for action in (_touch, _chmod):
        before = (await support.fetch(src, by_path["i.txt"].ref)).source_revision
        action(root / "i.txt")
        (again,) = await _pass_after(src, clock, done)
        assert again.path == "i.txt"
        assert again.source_revision == before
        assert again.change_key != by_path["i.txt"].change_key
        by_path["i.txt"] = again
        done = Checkpoint(f"fs1;{clock.value - MARGIN};-;")

    # A rename within its directory: the same id, the new path.
    os.rename(root / "g" / "h.txt", root / "g" / "renamed.txt")
    renamed = {c.path: c for c in await _pass_after(src, clock, done)}
    assert renamed["g/renamed.txt"].external_id == by_path["g/h.txt"].external_id
    done = Checkpoint(f"fs1;{clock.value - MARGIN};-;")

    # A directory with three files moved to another parent: all three, unchanged revisions.
    write(root, "j/k/l/n.txt", b"n")
    write(root, "j/k/l/o.txt", b"o")
    settle()
    done = Checkpoint(f"fs1;{settle()};-;")
    os.rename(root / "j" / "k" / "l", root / "b" / "l")
    moved = {c.path: c for c in await _pass_after(src, clock, done)}
    for name in ("m.txt", "n.txt", "o.txt"):
        assert moved[f"b/l/{name}"].external_id == file_id(root / "b" / "l" / name)
        assert moved[f"b/l/{name}"].kind == "changed"
    assert moved["b/l/m.txt"].source_revision == by_path["j/k/l/m.txt"].source_revision
    done = Checkpoint(f"fs1;{clock.value - MARGIN};-;")

    # A new file is reported as changed (the engine logs it added).
    write(root, "new.txt", b"new")
    (new,) = await _pass_after(src, clock, done)
    assert (new.kind, new.path) == ("changed", "new.txt")
    done = Checkpoint(f"fs1;{clock.value - MARGIN};-;")

    # A hard link to an item: the item is reported with the marker.
    os.link(root / "a.txt", outside / "second-name")
    (linked,) = await _pass_after(src, clock, done)
    assert linked.path == "a.txt"
    assert str(linked.source_revision).startswith("meta:")


def _acl(path: Path) -> None:
    set_acl(path, acl(6, 4, 0, mask=4, groups=[(5001, 4)]))  # a synthetic group id


def _chown(path: Path) -> None:
    os.chown(path, 5002, 5003)  # synthetic ids


async def test_a_permission_change_gives_a_new_key(root: Path, clock: Clock) -> None:
    """Criterion 8 (M04-7): ``chmod``, ``chown`` (as root) and an ACL change on a file are each
    reported in the next pass with the same revision and a new change key."""
    write(root, "f.txt", b"synthetic")
    src = support.source(root)
    clock.value = settle() + MARGIN
    first, _, done = await support.full_pass(src)
    (previous,) = first
    actions = [_chmod]
    if acl_supported(root):
        actions.append(_acl)
    if is_root():
        actions.append(_chown)
    for action in actions:
        action(root / "f.txt")
        (again,) = await _pass_after(src, clock, done)
        assert again.path == "f.txt"
        assert again.source_revision == previous.source_revision
        assert again.change_key != previous.change_key
        previous = again
        done = Checkpoint(f"fs1;{clock.value - MARGIN};-;")


async def test_a_change_after_its_visit_is_in_the_next_pass(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass clock runs 0.26 s ahead of the ``ctime`` clock; a margin of 0.3 s covers it."""
    monkeypatch.setattr(local_backend, "CLOCK_MARGIN_NS", 300_000_000)
    write(root, "a.txt", b"a")
    write(root, "b.txt", b"b")
    time.sleep(0.2)
    clock.value = time.time_ns() + 260_000_000  # since of the next pass: 40 ms ago
    src = support.source(root, page_size=1)
    page = await support.changes(src, None)
    assert [c.path for c in page.changes] == ["a.txt"]
    write(root, "a.txt", b"modified after its visit")
    rest, _, done = await support.full_pass(src, page.next_checkpoint)
    assert [c.path for c in rest] == ["b.txt"]
    later = await _pass_after(src, clock, done)
    assert [(c.path, c.kind) for c in later] == [("a.txt", "changed")]


async def test_a_time_equal_to_since_is_reported(root: Path, clock: Clock) -> None:
    path = write(root, "edge.txt", b"edge")
    os.utime(path, ns=(10**18, 10**18))
    since = os.stat(path).st_ctime_ns
    clock.value = since + 1
    found, _, _ = await support.full_pass(support.source(root), Checkpoint(f"fs1;{since};-;"))
    assert [c.path for c in found] == ["edge.txt"]


@pytest.mark.parametrize(
    "value", ["", "fs1", "fs2;1;-;", "fs1;01;-;", "fs1;x;-;", "fs1;-;-;a", "fs1;1;2;%u0041"]
)
async def test_a_checkpoint_it_did_not_write_starts_a_full_pass(
    root: Path, clock: Clock, value: str
) -> None:
    write(root, "a.txt")
    clock.value = settle() + MARGIN
    batch = await support.changes(support.source(root), Checkpoint(value) if value else None)
    assert [(c.kind, c.path) for c in batch.changes] == [("added", "a.txt")]
    assert batch.complete
    assert batch.next_checkpoint == Checkpoint(f"fs1;{clock.value - MARGIN};-;")


async def test_a_since_after_the_clock_starts_a_full_pass(root: Path, clock: Clock) -> None:
    write(root, "a.txt")
    clock.value = settle()
    batch = await support.changes(support.source(root), Checkpoint(f"fs1;{clock.value + 1};-;"))
    assert [c.kind for c in batch.changes] == ["added"]


async def test_kinds_and_checkpoints_of_a_paged_first_pass(root: Path, clock: Clock) -> None:
    for name in ("a", "b", "c"):
        write(root, name)
    clock.value = start = settle()
    src = support.source(root, page_size=1)
    batch = await support.changes(src, None)
    assert batch.next_checkpoint == Checkpoint(f"fs1;-;{start};a")
    assert not batch.complete
    batch = await support.changes(src, batch.next_checkpoint)
    assert batch.next_checkpoint == Checkpoint(f"fs1;-;{start};b")
    assert [c.kind for c in batch.changes] == ["added"]
    clock.value = start + 5  # a later call of the same pass keeps the pass's start
    batch = await support.changes(src, batch.next_checkpoint)
    assert batch.next_checkpoint == Checkpoint(f"fs1;-;{start};c")
    batch = await support.changes(src, batch.next_checkpoint)
    assert batch.changes == ()
    assert batch.complete
    assert batch.next_checkpoint == Checkpoint(f"fs1;{start - MARGIN};-;")


async def test_discover_changes_and_fetch_agree(root: Path, clock: Clock) -> None:
    _tree(root)
    clock.value = settle()
    src = support.source(root, limit=100)
    found, _, _ = await support.full_pass(src)
    listed = {i.ref.external_id: i for i in (await support.discover(src)).items}
    for change in found:
        item = listed[change.external_id]
        assert (item.ref.path, item.ref.source_revision) == (change.path, change.source_revision)
        assert item.collection_id == change.collection_id == "share"
        if item.status == "available" and str(change.source_revision).startswith("sha256:"):
            fetched = await support.fetch(src, change.ref)
            assert (fetched.path, fetched.source_revision) == (change.path, change.source_revision)
            assert fetched.title == change.title
