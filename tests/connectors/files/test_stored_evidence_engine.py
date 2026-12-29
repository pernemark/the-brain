"""Evidence that the engine's own read or a reconcile stored outside the walk, through the real
engine on PostgreSQL (``docs/work/M04-26.md`` criteria 1 to 7; D5, D13): the next pass reports the
file even when it reads the state it knows. Visibility is asked of ``brain.permissions``; ``quiet``
is a further pass that reports nothing. Synthetic trees only.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from brain.connectors.files.backend import TooLarge
from brain.core.catalog import evidence
from brain.core.connector_api import Change
from brain.permissions import collection_states
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.acl_support import acl, set_acl
from tests.connectors.files.engine_rig import HOST, files_rig, kinds
from tests.connectors.files.stored_evidence_seam import ENGINE, PASS, Engine, Proc, Reports, sees
from tests.connectors.files.support import file_id, needs_known_evidence
from tests.connectors.files.walk_seam import Seam, tree, unknown_state
from tests.core.engine_support import Rig

pytestmark = pytest.mark.anyio
STRANGER = f"fs:other/{HOST}"
NAMED = f"fs:uid/{HOST}/5001"
ONLY_NAMED = acl(0, 0, 0, mask=4, users=[(5001, 4)])  # its own owner may not read it
INCOMPLETE = pytest.mark.parametrize("incomplete", [False, True], ids=["walk", "sweep"])


def _readable(path: Path) -> bool:
    """Whether the platform can read the file: a user that no mode stops can, another cannot. A
    file that it cannot read is denied, so its evidence is ``error`` (``docs/work/M12-100.md``,
    amendment, point 1), whatever its permissions say."""
    return os.access(path, os.R_OK)


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


def _large(root: Path, name: str, rig: Rig) -> str:
    """The file ``name`` past the size limit (sparse): an item by title only, ``meta:``."""
    os.truncate(root / name, rig.settings.max_item_bytes + 1)
    return file_id(root / name)


def _only(found: list[Change], ext: str) -> Change:
    assert [(c.kind, c.external_id) for c in found] == [("changed", ext)]
    return found[0]


def _seam(monkeypatch: pytest.MonkeyPatch, incomplete: bool) -> Seam:
    """With ``incomplete`` the walk never reads ``d``: what is in it is the sweep's. A reconcile
    reads it."""
    seam = Seam(monkeypatch)
    seam.only_changes = True
    if incomplete:
        seam.walk_lists[("d",)] = TooLarge
    return seam


@INCOMPLETE
@pytest.mark.parametrize("large", [False, True], ids=["content", "over the limit"])
async def test_a_directory_open_only_for_a_reconcile(
    engine_url: str,
    open_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    incomplete: bool,
    large: bool,
) -> None:
    """Way 1: no error anywhere. Closing ``d`` moves none of the file's own times."""
    needs_known_evidence()
    ext = tree(open_root, "d/f.bin", "x/g")["d/f.bin"]
    (open_root / "d").chmod(0o700)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        if large:
            assert _large(open_root, "d/f.bin", rig) == ext
        await rig.sync()
        assert not await sees(rig, ext, STRANGER)
        (open_root / "d").chmod(0o755)
        await rig.reconcile()
        assert await sees(rig, ext, STRANGER)
        (open_root / "d").chmod(0o700)
        _seam(monkeypatch, incomplete)
        reports = Reports(monkeypatch)
        found = _only(await reports.of(rig), ext)
        assert str(found.source_revision).startswith("meta:" if large else "sha256:")
        assert not unknown_state(open_root, found)
        assert not await sees(rig, ext, STRANGER)
        assert await kinds(rig, ext) == ["added", "changed"]
        assert await reports.of(rig) == []
        assert not await sees(rig, ext, STRANGER)


@INCOMPLETE
async def test_a_grant_against_a_read_that_names_nobody(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, incomplete: bool
) -> None:
    """The file grants one named user only and the closed directory its owner only: known evidence
    without principals. It grants nothing, so it is no grant of the catalog's. Where the platform
    cannot read the file, nobody sees it, the named user neither (:func:`_readable`)."""
    needs_known_evidence()
    ext = tree(open_root, "d/f.txt", "x/g")["d/f.txt"]
    set_acl(open_root / "d/f.txt", ONLY_NAMED)
    (open_root / "d").chmod(0o700)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        readable = _readable(open_root / "d/f.txt")
        held: tuple[str, list[str]] = ("known" if readable else "error", [])
        assert await rig.current_evidence(ext) == held
        (open_root / "d").chmod(0o755)
        await rig.reconcile()
        assert await sees(rig, ext, NAMED) is readable
        (open_root / "d").chmod(0o700)
        _seam(monkeypatch, incomplete)
        reports = Reports(monkeypatch)
        found = await reports.of(rig)
        if readable:
            _only(found, ext)
        else:  # ``error`` grants nothing, so closing the directory takes nothing away
            assert found == []
        assert await rig.current_evidence(ext) == held
        assert not await sees(rig, ext, NAMED)
        assert await reports.of(rig) == []


async def test_a_directory_closed_only_for_a_reconcile(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs_known_evidence()
    ext = tree(open_root, "d/f.txt", "x/g")["d/f.txt"]
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        (open_root / "d").chmod(0o700)
        await rig.reconcile()
        assert not await sees(rig, ext, STRANGER)
        (open_root / "d").chmod(0o755)
        reports = Reports(monkeypatch)
        _only(await reports.of(rig), ext)
        assert await sees(rig, ext, STRANGER)
        assert await reports.of(rig) == []


async def test_unknown_evidence_of_a_reconcile_stays_until_the_next(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 2: the catalog grants nothing, so an equal state stays quiet."""
    needs_known_evidence()
    ext = tree(open_root, "d/f.txt", "x/g")["d/f.txt"]
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        proc = Proc(monkeypatch, Seam(monkeypatch))
        proc.broken, proc.readers = "mountinfo", {ENGINE}
        await rig.reconcile()
        assert (await rig.current_evidence(ext))[0] == "unknown"
        proc.broken = None
        reports = Reports(monkeypatch)
        for _ in range(2):
            assert await reports.of(rig) == []
            assert not await sees(rig, ext, STRANGER)
        await rig.reconcile()
        assert await sees(rig, ext, STRANGER)
        assert await reports.of(rig) == []


@INCOMPLETE
@pytest.mark.parametrize("broken", ["mountinfo", "id map", "fdinfo"])
async def test_proc_unreadable_for_two_passes_and_not_for_the_engine(
    engine_url: str,
    open_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
    incomplete: bool,
) -> None:
    """Way 2: both passes read unknown evidence and the engine, between them, an open file."""
    needs_known_evidence()
    ext = tree(open_root, "d/f.txt")["d/f.txt"]
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        seam = _seam(monkeypatch, incomplete)
        proc, reports = Proc(monkeypatch, seam), Reports(monkeypatch)
        proc.broken = broken
        assert unknown_state(open_root, _only(await reports.of(rig), ext))
        assert await sees(rig, ext, STRANGER)
        assert (proc.refused, seam.swept.count("access")) == (1, int(incomplete))
        (open_root / "d").chmod(0o700)
        assert unknown_state(open_root, _only(await reports.of(rig), ext))
        assert not await sees(rig, ext, STRANGER)
        assert (await rig.current_evidence(ext))[0] == "known"

        # Unreadable for both it is reported once more (decision 4), and once when it is read again.
        proc.readers = {PASS, ENGINE}
        assert unknown_state(open_root, _only(await reports.of(rig), ext))
        assert (await rig.current_evidence(ext))[0] == "unknown"
        assert await reports.of(rig) == []
        proc.broken = None
        assert not unknown_state(open_root, _only(await reports.of(rig), ext))
        assert (await rig.current_evidence(ext))[0] == "known"
        assert not await sees(rig, ext, STRANGER)
        assert await reports.of(rig) == []


@INCOMPLETE
async def test_a_directory_open_only_for_the_engines_own_read(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, incomplete: bool
) -> None:
    needs_known_evidence()
    ext = tree(open_root, "d/f.txt", "x/g")["d/f.txt"]
    directory = open_root / "d"
    directory.chmod(0o700)
    engine = Engine()
    async with files_rig(engine_url, open_root, monkeypatch, lambda: engine) as rig:
        engine.before = lambda: directory.chmod(0o755)
        engine.after = lambda: directory.chmod(0o700)
        await rig.sync()
        assert await sees(rig, ext, STRANGER)
        engine.before = engine.after = lambda: None
        _seam(monkeypatch, incomplete)
        reports = Reports(monkeypatch)
        _only(await reports.of(rig), ext)
        assert not await sees(rig, ext, STRANGER)
        assert await reports.of(rig) == []


@INCOMPLETE
async def test_a_grant_stored_for_an_item_that_is_no_file_any_more(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, incomplete: bool
) -> None:
    """``lost_change``: a large file with a second link. The grant is placed in the catalog, so
    nothing of the file's state moves."""
    needs_known_evidence()
    tree(open_root, "d/large.bin", "x/g")
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        ext = _large(open_root, "d/large.bin", rig)
        await rig.sync()
        os.link(open_root / "d/large.bin", open_root / "second.bin")
        await rig.sync()
        assert (await rig.current_evidence(ext))[0] == "unknown"
        asset_id = (await rig.asset(ext))[0]
        async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
            stored = await evidence.record(conn, asset_id, "known", [STRANGER], datetime.now(UTC))
        assert stored.is_current
        assert await sees(rig, ext, STRANGER)
        _seam(monkeypatch, incomplete)
        reports = Reports(monkeypatch)
        found = _only(await reports.of(rig), ext)
        assert found.path == "d/large.bin"
        assert unknown_state(open_root, found)
        assert not await sees(rig, ext, STRANGER)
        assert (await rig.current_evidence(ext))[0] == "unknown"
        assert await reports.of(rig) == []


@INCOMPLETE
async def test_a_file_over_the_limit_whose_evidence_the_pass_cannot_tell(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, incomplete: bool
) -> None:
    """Unknown evidence in the pass and the engine, and a grant of a reconcile between two such."""
    needs_known_evidence()
    tree(open_root, "d/large.bin")
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        ext = _large(open_root, "d/large.bin", rig)
        seam = Seam(monkeypatch)
        proc, reports = Proc(monkeypatch, seam), Reports(monkeypatch)
        proc.readers = {PASS, ENGINE}
        proc.broken = "mountinfo"
        await rig.sync()
        assert not await sees(rig, ext, STRANGER)
        proc.broken = None
        await rig.reconcile()
        assert await sees(rig, ext, STRANGER)
        proc.broken = "mountinfo"
        if incomplete:
            seam.walk_lists[("d",)] = TooLarge
        found = _only(await reports.of(rig), ext)
        assert str(found.source_revision).startswith("meta:")
        assert unknown_state(open_root, found)
        assert not await sees(rig, ext, STRANGER)
        assert await reports.of(rig) == []


@INCOMPLETE
async def test_an_unchanged_tree_is_quiet(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, incomplete: bool
) -> None:
    """Whatever evidence each file has: known, known without principals, unknown, ``error``."""
    needs_known_evidence()
    names = ("d/known", "d/nobody", "d/unknown", "d/error", "d/large")
    ids = tree(open_root, *names)
    (open_root / "d").chmod(0o700)
    set_acl(open_root / "d/nobody", ONLY_NAMED)
    (open_root / "d/unknown").chmod(0o004)  # others may read it and its owner may not
    engine = Engine()
    engine.broken = {ids["d/error"]}
    async with files_rig(engine_url, open_root, monkeypatch, lambda: engine) as rig:
        _large(open_root, "d/large", rig)
        await rig.sync()
        held = {name: await rig.current_evidence(ids[name]) for name in names}
        owner = f"fs:uid/{HOST}/{os.stat(open_root / 'd').st_uid}"
        assert owner in held["d/known"][1]
        assert owner in held["d/large"][1]
        assert [held[f"d/{name}"] for name in ("nobody", "unknown", "error")] == [
            ("known", []) if _readable(open_root / "d/nobody") else ("error", []),
            ("unknown", []) if _readable(open_root / "d/unknown") else ("error", []),
            ("error", []),
        ]
        seam = _seam(monkeypatch, incomplete)
        reports = Reports(monkeypatch)
        for _ in range(2):
            assert await reports.of(rig) == []
        assert seam.swept.count("access") == (2 * len(names) if incomplete else 0)
        await rig.reconcile()
        assert await reports.of(rig) == []


async def test_a_retired_collection_is_quiet(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One item the retired collection holds, with the grant it had, and one it hides: stored in no
    collection, with ``error`` evidence since a reconcile named the retired one for it."""
    needs_known_evidence()
    ids = tree(open_root, "d/held", "d/hidden")
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        await rig.rows(
            "UPDATE assets SET collection_id = NULL WHERE source_id = %s AND external_id = %s",
            rig.source_id,
            ids["d/hidden"],
        )
        async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
            state = await collection_states.find(conn, "files-engine", "share")
            assert state is not None
            assert await collection_states.retire(conn, state.id) is not None
        await rig.reconcile()
        assert (await rig.current_evidence(ids["d/held"]))[0] == "known"
        assert (await rig.current_evidence(ids["d/hidden"]))[0] == "error"
        reports = Reports(monkeypatch)
        for _ in range(2):
            assert await reports.of(rig) == []
            for ext in ids.values():
                assert not await sees(rig, ext, STRANGER)
