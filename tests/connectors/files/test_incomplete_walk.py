"""A pass whose walk missed something reads again what its sweep would keep
(``docs/work/M04-24.md`` criteria 2 to 9, decisions 1 to 3). Synthetic trees only.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from brain.connectors.files import FileShareConnector, key_calc, passes, scan_calc, walk, walk_phase
from brain.connectors.files.backend import BackendFailure, TooLarge, Unreadable, Vanished
from brain.connectors.files.errors import ListingFailed
from brain.core.connector_api import Change, Checkpoint, ItemRef, KnownItem, Source
from tests.connectors.files import support
from tests.connectors.files.support import MARGIN, Clock, Passes, file_id, settle, write
from tests.connectors.files.walk_seam import (
    Refused,
    Seam,
    empty,
    fill,
    small_directories,
    tree,
    unknown_state,
)

pytestmark = pytest.mark.anyio
HOST = "share.test"
OTHER = f"fs:other/{HOST}"
D = ("d",)


def _source(root: Path, limit: int | None = None, **extra: object) -> Source:
    return support.source_with(root, {"principal_host": HOST, **extra}, limit)


def _phases(starts: list[Checkpoint]) -> list[str]:
    return [start.value.split(";")[3] for start in starts]


def _kinds(found: list[Change]) -> set[tuple[str, str]]:
    assert len({c.external_id for c in found}) == len(found)
    return {(c.kind, c.external_id) for c in found}


async def _evidence(src: Source, ext: str, path: str) -> frozenset[str]:
    evidence = await FileShareConnector().permissions(src, ItemRef(ext, path))
    return frozenset(evidence.principal_strings())


async def _pages(src: Source, checkpoint: Checkpoint | None) -> list[Change]:
    """The rest of the pass ``checkpoint`` is in."""
    found, _, _ = await support.full_pass(src, checkpoint, guard=False)
    return found


# --- criterion 2: below a refused directory ---------------------------------------------------


async def test_everything_below_a_refused_directory_is_deleted(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = tree(root, "d/a", "d/s/b", "beside")
    for name in ("d/big", "d/s/big"):
        write(root, name, b"x" * 200)
        ids[name] = file_id(root / name)
    run = Passes(_source(root, limit=100), clock)
    first = {c.external_id: c for c in await run.run()}
    assert str(first[ids["d/big"]].source_revision).startswith("meta:")
    own = file_id(root / "d")  # as reconcile would hold it (``directory_too_large``)
    support.view_of(run.src).put(KnownItem(own, "d", False, "meta:1:2:3", None))
    small_directories(monkeypatch)
    fill(root / "d")
    found = _kinds(await run.run())
    below = {("deleted", ids[name]) for name in ("d/a", "d/s/b", "d/big", "d/s/big")}
    assert found - {("changed", own)} == below
    assert await run.run() == []
    assert not support.view_of(run.src).items()[own].deleted


async def test_a_backend_failure_while_the_sweep_lists_a_directory(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree(root, "d/a", "d/s/b", "beside")
    run = Passes(_source(root), clock)
    await run.run()
    before = support.view_of(run.src).items()
    seam = Seam(monkeypatch)
    seam.walk_lists[D] = TooLarge
    seam.sweep_lists[D] = BackendFailure
    with pytest.raises(ListingFailed) as raised:
        await run.run(guard=False)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert support.view_of(run.src).items() == before


# --- criteria 3 and 8: the fact, from page to page --------------------------------------------


@pytest.mark.parametrize("bound", ["page_size", "visits"])
async def test_the_fact_survives_paging(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch, bound: str
) -> None:
    ids = tree(root, "d/a", "d/b", "e", "f/g", "h")
    run = Passes(_source(root, page_size=1 if bound == "page_size" else 100), clock)
    await run.run()
    if bound == "visits":
        monkeypatch.setattr(passes, "VISIT_BUDGET", 1)
    small_directories(monkeypatch)
    fill(root / "d")
    for name in ("e", "h"):  # changes after the refused directory, so ``page_size`` ends pages
        write(root, name, b"rewritten")
    clock.value = settle() + MARGIN
    found, starts, run.checkpoint = await support.full_pass(run.src, run.checkpoint)
    assert _kinds(found) == {
        ("deleted", ids["d/a"]),
        ("deleted", ids["d/b"]),
        ("changed", ids["e"]),
        ("changed", ids["h"]),
    }
    phases = _phases(starts)
    assert phases[0] == "w"
    assert set(phases[1:]) == {"m", "r"}
    assert phases.count("r") >= 2
    empty(root / "d")
    clock.value = settle() + MARGIN
    found, starts, _ = await support.full_pass(run.src, run.checkpoint)
    assert _kinds(found) == {("added", ids["d/a"]), ("added", ids["d/b"])}
    assert set(_phases(starts)) == {"w", "s"}


async def test_an_earlier_checkpoint_continues_its_pass(root: Path, clock: Clock) -> None:
    tree(root, "a", "b")
    clock.value = settle() + MARGIN
    for letter, expected in (("w", ["b"]), ("m", ["b"]), ("x", ["a", "b"])):
        checkpoint = Checkpoint(f"fs2;-;{clock.value};{letter};a")
        found = await _pages(support.with_view(_source(root)), checkpoint)
        assert [c.path for c in found] == expected


# --- criterion 4: refused on resume -----------------------------------------------------------


async def _stopped_at_d_a(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> tuple[Source, Checkpoint, dict[str, str]]:
    """A source with every file known, in a pass whose first page ended at ``d/a``."""
    ids = tree(root, "d/a", "d/b", "d/c", "e")
    run = Passes(_source(root), clock)
    await run.run()
    monkeypatch.setattr(passes, "VISIT_BUDGET", 2)
    clock.value = settle() + MARGIN
    batch = await support.changes(run.src, run.checkpoint)
    assert not batch.changes
    assert batch.next_checkpoint.value.endswith(";w;d/a")
    return run.src, batch.next_checkpoint, ids


@pytest.mark.parametrize("still", [True, False], ids=["still too large", "within the limit again"])
async def test_a_directory_refused_on_resume(
    open_root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch, still: bool
) -> None:
    support.needs_known_evidence()
    root = open_root
    src, checkpoint, ids = await _stopped_at_d_a(root, clock, monkeypatch)
    small_directories(monkeypatch)
    fill(root / "d")
    for name in ("d/b", "d/c"):
        (root / name).chmod(0o600)
    if not still:
        Seam(monkeypatch).before_sweep.append(lambda: empty(root / "d"))
    found = await _pages(src, checkpoint)
    if still:
        assert _kinds(found) == {("deleted", ids[name]) for name in ("d/a", "d/b", "d/c")}
        return
    assert _kinds(found) == {("changed", ids["d/b"]), ("changed", ids["d/c"])}
    for name in ("d/b", "d/c"):
        assert OTHER not in await _evidence(src, ids[name], name)
    assert OTHER in await _evidence(src, ids["d/a"], "d/a")


@pytest.mark.parametrize("instead", ["nothing", "file"])
async def test_the_directory_it_resumes_in_is_gone(
    open_root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch, instead: str
) -> None:
    """``d`` is away while its parent is listed on resume: the cursor shows that the walk
    skipped the rest of it."""
    support.needs_known_evidence()
    root, aside = open_root, open_root.parent / "aside"
    src, checkpoint, ids = await _stopped_at_d_a(root, clock, monkeypatch)
    (root / "d" / "b").chmod(0o600)
    (root / "d").rename(aside)
    if instead == "file":
        write(root, "d")

    def back() -> None:
        (root / "d").unlink(missing_ok=True)
        aside.rename(root / "d")

    Seam(monkeypatch).before_sweep.append(back)
    found = {c.external_id: c for c in await _pages(src, checkpoint)}
    assert found[ids["d/b"]].kind == "changed"
    assert OTHER not in await _evidence(src, ids["d/b"], "d/b")
    assert not {ids["d/a"], ids["d/c"], ids["e"]} & set(found)


# --- criterion 5: refused in the walk, listed again at the sweep ------------------------------


def _too_large(root: Path, seam: Seam) -> None:
    fill(root / "d")
    seam.before_sweep.append(lambda: empty(root / "d"))


def _unreadable(root: Path, seam: Seam) -> None:
    del root
    seam.walk_lists[D] = Unreadable


def _renamed_away(root: Path, seam: Seam) -> None:
    aside = root.parent / "aside"
    seam.before_list[D] = lambda: (root / "d").rename(aside)
    seam.before_sweep.append(lambda: aside.rename(root / "d"))


@pytest.mark.parametrize("refuse", [_too_large, _unreadable, _renamed_away])
async def test_a_directory_refused_for_the_walk_only(
    open_root: Path,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    refuse: Callable[[Path, Seam], None],
) -> None:
    support.needs_known_evidence()
    root = open_root
    ids = tree(root, "d/narrowed", "d/rewritten", "d/same", "d/s/deep", "e")
    run = Passes(_source(root), clock)
    first = {c.external_id: c for c in await run.run()}
    small_directories(monkeypatch)
    seam = Seam(monkeypatch)
    (root / "d/narrowed").chmod(0o600)
    write(root, "d/rewritten", b"new content")
    refuse(root, seam)
    found = {c.external_id: c for c in await run.run(guard=False)}
    assert {(c.kind, c.path) for c in found.values()} == {
        ("changed", "d/narrowed"),
        ("changed", "d/rewritten"),
    }
    narrowed = found[ids["d/narrowed"]]
    assert narrowed.source_revision == first[narrowed.external_id].source_revision
    assert not unknown_state(root, narrowed)
    assert OTHER not in await _evidence(run.src, narrowed.external_id, "d/narrowed")
    assert found[ids["d/rewritten"]].source_revision == scan_calc.sha256_revision(b"new content")
    seam.walk_lists.clear()
    assert await run.run(guard=False) == []  # what the sweep reported is the settled state


# --- criterion 6: a live file without a result in the walk ------------------------------------


@pytest.mark.parametrize("cause", ["second link", "rewritten", "gone"])
async def test_a_file_without_a_result_in_the_walk(
    open_root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    support.needs_known_evidence()
    root = open_root
    ids = tree(root, "f", "g")
    run = Passes(_source(root), clock)
    await run.run()
    seam = Seam(monkeypatch)
    (root / "f").chmod(0o600)
    if cause == "second link":
        os.link(root / "f", root.parent / "second")
        seam.before_sweep.append((root.parent / "second").unlink)
    elif cause == "rewritten":
        write(root, "f", b"rewritten")
        seam.walk_reads[("f",)] = Vanished
    else:
        seam.walk_access[("f",)] = Vanished
    (found,) = await run.run(guard=False)
    assert (found.kind, found.external_id) == ("changed", ids["f"])
    assert not unknown_state(root, found)
    seam.walk_access.clear()
    assert OTHER not in await _evidence(run.src, ids["f"], "f")
    content = b"rewritten" if cause == "rewritten" else b"f"
    assert found.source_revision == scan_calc.sha256_revision(content)


async def test_a_file_without_a_result_in_the_sweep_either(
    open_root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    support.needs_known_evidence()
    root = open_root
    ids = tree(root, "f", "g")
    run = Passes(_source(root), clock)
    first = {c.external_id: c for c in await run.run()}
    seam = Seam(monkeypatch)
    (root / "f").chmod(0o600)
    seam.walk_access[("f",)] = seam.sweep_access[("f",)] = Vanished
    keys = []
    for _ in range(3):
        (found,) = await run.run(guard=False)
        assert (found.kind, found.path) == ("changed", "f")
        assert found.source_revision == first[ids["f"]].source_revision
        assert unknown_state(root, found)
        keys.append(found.change_key)
    assert len({key_calc.state_of(key) for key in keys}) == 1
    assert len(set(keys)) == 3
    seam.walk_access.clear()
    (found,) = await run.run(guard=False)  # the settled state
    assert not unknown_state(root, found)
    assert await run.run(guard=False) == []


async def test_a_file_that_changes_while_both_phases_hash_it(
    open_root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also without a known revision: the entry's marker stands in for it."""
    root = open_root
    ids = tree(root, "f", "g")
    run = Passes(_source(root), clock)
    first = {c.external_id: c for c in await run.run()}
    seam = Seam(monkeypatch)
    reads: tuple[Refused, Refused] = (seam.walk_reads, seam.sweep_reads)
    for refused in reads:
        refused[("f",)] = Vanished
    write(root, "f", b"rewritten")
    (found,) = await run.run(guard=False)
    assert unknown_state(root, found)
    assert found.source_revision == first[ids["f"]].source_revision
    view = support.view_of(run.src)
    view.put(KnownItem(ids["f"], "f", False, None, found.change_key))
    (found,) = await run.run(guard=False)
    assert unknown_state(root, found)
    assert str(found.source_revision).startswith("meta:")


async def test_a_new_file_reported_and_then_missed_in_one_page(
    open_root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reported at ``a/f``, then met at ``b/f`` without a result, then back and narrowed."""
    support.needs_known_evidence()
    root = open_root
    monkeypatch.setattr(walk_phase, "LOOKUP_CHUNK", 1)
    ids = tree(root, "a/f", "b/keep")
    run = Passes(_source(root), clock)
    seam = Seam(monkeypatch)
    seam.walk_access[("b", "f")] = Vanished

    def back() -> None:
        (root / "b/f").rename(root / "a/f")
        (root / "a/f").chmod(0o600)

    seam.before_list[("b",)] = lambda: (root / "a/f").rename(root / "b/f")
    seam.before_sweep.append(back)
    found = [c for c in await run.run(guard=False) if c.external_id == ids["a/f"]]
    assert [(c.kind, c.path) for c in found] == [("added", "a/f"), ("changed", "a/f")]
    assert not unknown_state(root, found[1])
    assert OTHER not in await _evidence(run.src, ids["a/f"], "a/f")


# --- criterion 7: the cost --------------------------------------------------------------------


async def test_a_complete_pass_reads_nothing_in_its_sweep(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree(root, "d/a", "d/s/b", "e")
    (root / "d" / "s" / "b").unlink()
    (root / "link").symlink_to("e")
    run = Passes(_source(root), clock)
    seam = Seam(monkeypatch)
    await run.run(guard=False)
    (root / "d" / "a").unlink()
    (deleted,) = await run.run(guard=False)
    assert deleted.kind == "deleted"
    assert seam.swept == []
    assert {path for page in seam.pages for path in page} == {()}  # the root, for the deletion


async def test_an_incomplete_pass_is_bounded(
    root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = tree(root, "d/a", "d/b", "d/s/c", "d/s/e", "f")
    run = Passes(_source(root), clock)
    seam = Seam(monkeypatch)
    seam.walk_lists[("x",)] = TooLarge
    (root / "x").mkdir()
    await run.run(guard=False)  # a full pass: the sweep hashes every file it keeps again
    assert seam.swept.count("access") == len(ids)
    assert seam.swept.count("read") == len(ids)
    assert [sorted(page) for page in seam.pages] == [[("d",), ("d", "s")]]

    monkeypatch.setattr(passes, "HASH_BUDGET", 1)
    again = _source(root)
    clock.value = settle() + MARGIN
    seam.pages, seam.swept = [], []
    found, starts, _ = await support.full_pass(again, guard=False)
    assert len(found) == len(ids)
    cursors = [s.value.split(";", 4)[4] for s in starts if s.value.split(";")[3] == "r"]
    # Each page stops at the item whose bytes used up the budget; the next starts after it.
    assert cursors == ["", *sorted(ids.values())[:-1]]
    assert seam.swept.count("read") == len(ids)
    assert all(len(set(page)) == len(page) for page in seam.pages)


# --- criterion 9: too deep --------------------------------------------------------------------


async def test_a_known_item_too_deep_is_deleted(root: Path, clock: Clock) -> None:
    name = "/".join(["d"] * (walk.MAX_DEPTH + 1) + ["f"])
    assert name.count("/") + 1 == walk.MAX_DEPTH + 2
    write(root, name)
    src = _source(root)
    ext = file_id(root / name)
    support.view_of(src).put(KnownItem(ext, name, False, "sha256:" + "0" * 64, None))
    clock.value = settle() + MARGIN
    found, starts, _ = await support.full_pass(src)
    assert _kinds(found) == {("deleted", ext)}
    assert _phases(starts) == ["s"]  # the path decides it: not a gap of the walk
