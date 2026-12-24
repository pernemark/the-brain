"""A pass that left out entries of an unknown number is ``partial`` (``docs/work/M12-44.md``
criteria 1 to 3, decisions 1 to 3). Synthetic trees only.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from brain.connectors.files import checkpoint_policy, links_policy, passes, walk
from brain.connectors.files.backend import Unreadable, Vanished
from brain.core.connector_api import ChangeBatch, Checkpoint, Source
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import write
from tests.connectors.files.test_walk import _simulate
from tests.connectors.files.walk_seam import Seam, fill, small_directories

pytestmark = pytest.mark.anyio


@dataclass
class Case:
    root: Path
    monkeypatch: pytest.MonkeyPatch
    recorder: OsRecorder
    limit: int | None = None


def _too_large(case: Case) -> None:
    small_directories(case.monkeypatch)
    fill(case.root / "d")


def _too_deep(case: Case) -> None:
    case.monkeypatch.setattr(walk, "MAX_DEPTH", 1)
    write(case.root, "d/s/f", b"f")


def _too_long(case: Case) -> None:
    case.monkeypatch.setattr(walk, "MAX_PATH_CHARS", 5)
    write(case.root, "d/abcdef", b"f")


def _unreadable(case: Case) -> None:
    Seam(case.monkeypatch).walk_lists[("d",)] = Unreadable


def _other_file_system(case: Case) -> None:
    write(case.root, "mnt/inner.txt", b"never listed")
    _simulate(case.recorder, case.monkeypatch)


def _not_items(case: Case) -> None:
    (case.root / "link").symlink_to("e")
    os.mkfifo(case.root / "pipe")
    os.link(case.root / "e", case.root / "hard")


def _file_too_large(case: Case) -> None:
    case.limit = 3
    write(case.root, "d/big", b"x" * 9)


def _link_too_long(case: Case) -> None:
    link = links_policy.link
    case.monkeypatch.setattr(
        links_policy, "link", lambda base, names: None if names == ("e",) else link(base, names)
    )


def _changed_while_read(case: Case) -> None:
    Seam(case.monkeypatch).walk_reads[("e",)] = Vanished


def _gone_before_listed(case: Case) -> None:
    Seam(case.monkeypatch).before_list[("d",)] = lambda: shutil.rmtree(case.root / "d")


TABLE: list[tuple[Callable[[Case], None] | None, bool]] = [
    (None, False),
    (_too_large, True),
    (_too_deep, True),
    (_too_long, True),
    (_unreadable, False),
    (_other_file_system, False),
    (_not_items, False),
    (_file_too_large, False),
    (_link_too_long, False),
    (_changed_while_read, False),
    (_gone_before_listed, False),
]
ROWS = pytest.mark.parametrize(
    ("make", "partial"),
    TABLE,
    ids=["whole" if make is None else make.__name__.lstrip("_") for make, _ in TABLE],
)


def _case(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    recorder: OsRecorder,
    make: Callable[[Case], None] | None,
) -> Source:
    write(root, "d/a", b"a")
    write(root, "e", b"e")
    case = Case(root, monkeypatch, recorder)
    if make is not None:
        make(case)
    return support.source(root, limit=case.limit)


async def _batches(
    src: Source, checkpoint: Checkpoint | None = None
) -> list[tuple[str, ChangeBatch]]:
    """The rest of a pass: each batch with the phase of the call that made it."""
    found: list[tuple[str, ChangeBatch]] = []
    while len(found) < 100:
        state = None if checkpoint is None else checkpoint_policy.parse(checkpoint.value)
        phase = "w" if state is None or state.phase != checkpoint_policy.SWEEP else "s"
        batch = await support.changes(src, checkpoint, guard=False)
        found.append((phase, batch))
        checkpoint = batch.next_checkpoint
        if batch.complete:
            return found
    raise AssertionError("the pass did not complete")


# --- criteria 1 and 2: the table ---------------------------------------------------------------


@ROWS
async def test_discover(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    recorder: OsRecorder,
    make: Callable[[Case], None] | None,
    partial: bool,
) -> None:
    src = _case(root, monkeypatch, recorder, make)
    assert (await support.discover(src, guard=False)).partial is partial


@ROWS
async def test_changes(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    recorder: OsRecorder,
    make: Callable[[Case], None] | None,
    partial: bool,
) -> None:
    batches = await _batches(_case(root, monkeypatch, recorder, make))
    assert any(batch.partial for _, batch in batches) is partial
    assert not any(batch.partial for phase, batch in batches if phase == "s")


# --- criterion 3: several pages ----------------------------------------------------------------

PAGES = pytest.mark.parametrize("size", [1, 3])


def _files(root: Path, *names: str) -> None:
    for name in names:
        write(root, name, name.encode())


def _paged(root: Path, size: int) -> Source:
    return support.source_with(root, {"page_size": size})


@PAGES
async def test_a_directory_refused_in_the_first_page(
    root: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    small_directories(monkeypatch)
    (root / "a-big").mkdir()
    fill(root / "a-big")
    _files(root, "b", "c", "d", "e", "f")
    batches = await _batches(_paged(root, size))
    walked = [batch.partial for phase, batch in batches if phase == "w"]
    assert len(walked) > 1
    assert walked[0] is True
    assert walked[-1] is False  # later pages do not enter it again


async def _stopped(root: Path, size: int) -> tuple[Source, Checkpoint]:
    """A pass whose first page ended at the last of ``size`` files of ``d``, more following."""
    names = [f"d/f{index}" for index in range(size + 2)]
    _files(root, *names, "e")
    src = _paged(root, size)
    batch = await support.changes(src, None, guard=False)
    assert not batch.partial
    assert batch.next_checkpoint.value.endswith(f";w;d/f{size - 1}")
    return src, batch.next_checkpoint


async def _rest(src: Source, checkpoint: Checkpoint) -> tuple[bool, set[str]]:
    batches = await _batches(src, checkpoint)
    seen = {change.path for _, batch in batches for change in batch.changes if change.path}
    return any(batch.partial for _, batch in batches), seen


@PAGES
async def test_a_directory_refused_on_the_way(
    root: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    src, checkpoint = await _stopped(root, size)
    small_directories(monkeypatch)
    fill(root / "d")
    assert (await _rest(src, checkpoint))[0]


def _removed(root: Path) -> None:
    shutil.rmtree(root / "d")


def _moved_before(root: Path) -> None:
    (root / "d").rename(root / "0")


def _replaced(root: Path) -> None:
    shutil.rmtree(root / "d")
    write(root, "d", b"a file")


@PAGES
@pytest.mark.parametrize("change", [_removed, _moved_before, _replaced])
async def test_a_directory_on_the_way_is_gone(
    root: Path, change: Callable[[Path], None], size: int
) -> None:
    src, checkpoint = await _stopped(root, size)
    change(root)
    assert (await _rest(src, checkpoint))[0]


@PAGES
async def test_a_directory_on_the_way_is_gone_between_its_listing_and_its_use(
    root: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    src, checkpoint = await _stopped(root, size)
    Seam(monkeypatch).before_list[("d",)] = lambda: (root / "d").rename(root / "0")
    assert (await _rest(src, checkpoint))[0]


@PAGES
async def test_a_directory_on_the_way_that_is_unreadable_now(
    root: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    src, checkpoint = await _stopped(root, size)
    Seam(monkeypatch).walk_lists[("d",)] = Unreadable
    assert not (await _rest(src, checkpoint))[0]


@PAGES
async def test_the_last_visited_file_is_removed(root: Path, size: int) -> None:
    src, checkpoint = await _stopped(root, size)
    (root / f"d/f{size - 1}").unlink()
    partial, seen = await _rest(src, checkpoint)
    assert not partial
    assert {f"d/f{size}", f"d/f{size + 1}", "e"} <= seen  # every entry after it is visited


@pytest.mark.parametrize("when", ["before the page", "between listing and use"])
async def test_the_last_visited_directory_moves_behind_the_walk(
    root: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """The accepted limit (decision 1): its files are not visited, and the pass is not
    partial."""
    _files(root, "a", "d/x", "e")
    src = _paged(root, 100)
    monkeypatch.setattr(passes, "VISIT_BUDGET", 2)
    batch = await support.changes(src, None, guard=False)
    assert batch.next_checkpoint.value.endswith(";w;d")

    def move() -> None:
        (root / "d").rename(root / "0")

    if when == "before the page":
        move()
    else:
        Seam(monkeypatch).before_list[("d",)] = move
    partial, seen = await _rest(src, batch.next_checkpoint)
    assert not partial
    assert seen == {"e"}


@PAGES
async def test_a_directory_behind_the_place_to_resume_goes_between_listing_and_use(
    root: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    """Not on the way, though the cursor is deeper than it: not partial."""
    src, checkpoint = await _stopped(root, size)
    write(root, "x/inner", b"inner")
    Seam(monkeypatch).before_list[("x",)] = lambda: shutil.rmtree(root / "x")
    assert not (await _rest(src, checkpoint))[0]


# --- the flag is not taken back by what the same walk sees later --------------------------------


@PAGES
async def test_a_path_too_long_before_the_last_visited_file_is_gone(
    root: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    src, checkpoint = await _stopped(root, size)
    write(root, "abcdefghij", b"too long")  # before ``d``: seen before the cursor's directory
    monkeypatch.setattr(walk, "MAX_PATH_CHARS", 5)
    (root / f"d/f{size - 1}").unlink()
    assert (await support.changes(src, checkpoint, guard=False)).partial


async def test_a_directory_over_the_limit_before_one_that_goes(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    small_directories(monkeypatch)
    (root / "a-big").mkdir()
    fill(root / "a-big")
    write(root, "x/inner", b"inner")
    Seam(monkeypatch).before_list[("x",)] = lambda: shutil.rmtree(root / "x")
    assert (await support.changes(support.source(root), None, guard=False)).partial
