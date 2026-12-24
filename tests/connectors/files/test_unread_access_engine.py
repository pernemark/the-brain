"""A known file whose access facts cannot be read, through the real engine on PostgreSQL
(``docs/work/M04-24.md``, amendment of 2026-12-24; D5, D13): it is reported again even when the view
holds the same state, because the engine may have read evidence of its own in between. Visibility is
asked of ``brain.permissions``. Synthetic trees only.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.connectors.files import evidence_calc
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    TooLarge,
    Unreadable,
    Vanished,
)
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.engine_rig import files_rig, kinds
from tests.connectors.files.support import needs_known_evidence
from tests.connectors.files.test_incomplete_walk_engine import _stranger_sees
from tests.connectors.files.walk_seam import Seam, tree

pytestmark = pytest.mark.anyio
FILE = ("d", "f.txt")


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


def _fail(seam: Seam, error: type[BackendError] | None) -> None:
    """The walk's and the sweep's access read of the file end in ``error`` from now on."""
    for refused in (seam.walk_access, seam.sweep_access):
        refused.clear()
        if error is not None:
            refused[FILE] = error


@pytest.mark.parametrize("incomplete", [False, True], ids=["in the walk", "in the sweep"])
@pytest.mark.parametrize("first", [Vanished, BackendFailure, None])
async def test_a_closed_directory_whose_file_cannot_be_read(
    engine_url: str,
    open_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: type[BackendError] | None,
    incomplete: bool,
) -> None:
    """Pass 1 ends in ``first``, while the engine's own read still finds the file open. Then ``d``
    is closed (the file's own times stand still) and the pass's read ends in a backend error."""
    needs_known_evidence()
    ids = tree(open_root, "d/f.txt", "x/g")
    ext = ids["d/f.txt"]
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        seam = Seam(monkeypatch)
        seam.only_changes = True
        _fail(seam, first)
        await rig.sync()
        assert await _stranger_sees(rig, ext)
        (open_root / "d").chmod(0o700)
        _fail(seam, BackendFailure)
        if incomplete:
            seam.walk_lists[("d",)] = TooLarge
        await rig.sync()
        assert not await _stranger_sees(rig, ext)
        assert await kinds(rig, ids["x/g"]) == ["added"]


@pytest.mark.parametrize("first", [Vanished, BackendFailure])
async def test_facts_that_give_unknown_evidence_after_an_unread_state(
    engine_url: str,
    open_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: type[BackendError],
) -> None:
    needs_known_evidence()
    ext = tree(open_root, "d/f.txt", "x/g")["d/f.txt"]
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        seam = Seam(monkeypatch)
        seam.only_changes = True
        _fail(seam, first)
        await rig.sync()
        assert await _stranger_sees(rig, ext)
        _fail(seam, None)
        monkeypatch.setattr(evidence_calc, "evidence", lambda *_: None)
        await rig.sync()
        assert not await _stranger_sees(rig, ext)
        reported = await kinds(rig, ext)
        await rig.sync()  # read, and unknown as before: silent
        assert await kinds(rig, ext) == reported


@pytest.mark.parametrize("error", [BackendFailure, Unreadable, TooLarge])
async def test_an_error_that_lasts(
    engine_url: str,
    open_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: type[BackendError],
) -> None:
    """Its cost: one report for each complete pass, and none for the file beside it."""
    needs_known_evidence()
    ids = tree(open_root, "d/f.txt", "d/beside.txt")
    ext = ids["d/f.txt"]
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        seam = Seam(monkeypatch)
        _fail(seam, error)
        for passes in range(1, 4):
            await rig.sync()
            assert not await _stranger_sees(rig, ext)
            assert await kinds(rig, ext) == ["added", *["changed"] * passes]
        assert await kinds(rig, ids["d/beside.txt"]) == ["added"]
        assert await _stranger_sees(rig, ids["d/beside.txt"])
        _fail(seam, None)
        await rig.sync()
        assert await _stranger_sees(rig, ext)
        settled = await kinds(rig, ext)
        await rig.sync()
        assert await kinds(rig, ext) == settled
