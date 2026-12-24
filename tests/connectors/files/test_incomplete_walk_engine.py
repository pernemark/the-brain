"""A known file the walk misses keeps no earlier evidence, through the real engine on PostgreSQL
(``docs/work/M04-24.md`` criteria 1, 5 and 10; D5, D13). Visibility is asked of
``brain.permissions``. Synthetic trees only.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.engine_rig import HOST, files_rig, kinds
from tests.connectors.files.support import file_id, needs_known_evidence, umask_zero, write
from tests.connectors.files.walk_seam import Seam, empty, fill, small_directories, tree
from tests.core.engine_support import Rig
from tests.permissions.support import scope, user

pytestmark = pytest.mark.anyio


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def _stranger_sees(rig: Rig, ext: str) -> bool:
    """Whether an account that only ``other`` grants anything may see the item."""
    asset_id = (await rig.asset(ext))[0]
    subject = user("stranger", f"fs:uid/{HOST}/4242", f"fs:other/{HOST}")
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        decision = await evaluator.decide(
            conn,
            subject,
            scope(rig.source_id, principals=subject),
            asset_id,
            freshness=Freshness(30 * 86_400),
        )
    return decision.visible


async def _live(rig: Rig) -> set[str]:
    rows = await rig.rows(
        "SELECT path FROM assets WHERE source_id = %s AND deleted_at IS NULL", rig.source_id
    )
    return {row[0] for row in rows}


async def test_a_file_below_a_directory_grown_too_large(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs_known_evidence()
    ids = tree(open_root, "d/s/f.txt", "beside.txt")
    below, beside = ids["d/s/f.txt"], ids["beside.txt"]
    small_directories(monkeypatch)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        assert await _stranger_sees(rig, below)
        fill(open_root / "d")
        (open_root / "d").chmod(0o700)
        await rig.sync()
        assert not await _stranger_sees(rig, below)
        assert "d/s/f.txt" not in await _live(rig)
        assert await kinds(rig, below) == ["added", "deleted"]
        await rig.reconcile()
        assert await kinds(rig, below) == ["added", "deleted"]
        assert not await _stranger_sees(rig, below)
        assert await kinds(rig, beside) == ["added"]
        assert await _stranger_sees(rig, beside)
        empty(open_root / "d")
        (open_root / "d").chmod(0o755)
        await rig.sync()
        assert await kinds(rig, below) == ["added", "deleted", "restored"]
        assert await _stranger_sees(rig, below)
        assert await kinds(rig, beside) == ["added"]


async def test_a_directory_too_large_for_the_walk_only(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs_known_evidence()
    ids = tree(open_root, "d/f.txt", "d/same.txt")
    small_directories(monkeypatch)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        assert await _stranger_sees(rig, ids["d/f.txt"])
        seam = Seam(monkeypatch)
        (open_root / "d/f.txt").chmod(0o600)
        for _ in range(3):
            fill(open_root / "d")
            seam.before_sweep.append(lambda: empty(open_root / "d"))
            await rig.sync()
            assert not seam.before_sweep
            assert not await _stranger_sees(rig, ids["d/f.txt"])
            assert (await rig.current_evidence(ids["d/f.txt"]))[0] == "known"
            assert await _stranger_sees(rig, ids["d/same.txt"])
        assert await kinds(rig, ids["d/f.txt"]) == ["added", "changed"]
        assert await kinds(rig, ids["d/same.txt"]) == ["added"]


async def test_a_large_file_that_gains_a_second_link(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs_known_evidence()
    second = open_root / "second.bin"
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        with umask_zero():
            path = write(open_root, "large.bin")
            os.truncate(path, rig.settings.max_item_bytes + 1)  # sparse
            path.chmod(0o644)
        ext = file_id(path)
        await rig.sync()
        assert await _stranger_sees(rig, ext)  # by title only: its content is never stored
        os.link(path, second)
        path.chmod(0o600)
        await rig.sync()
        assert not await _stranger_sees(rig, ext)
        assert "large.bin" in await _live(rig)
        hidden = await kinds(rig, ext)
        assert hidden == ["added", "changed"]
        await rig.sync()
        assert not await _stranger_sees(rig, ext)
        await rig.reconcile()
        assert not await _stranger_sees(rig, ext)
        after_reconcile = await kinds(rig, ext)
        assert not {"deleted", "restored"} & set(after_reconcile)
        await rig.sync()
        assert await kinds(rig, ext) == after_reconcile
        assert not await _stranger_sees(rig, ext)
        assert "large.bin" in await _live(rig)

        second.unlink()
        await rig.sync()
        assert (await kinds(rig, ext))[len(after_reconcile) :] == ["changed"]
        state, principals = await rig.current_evidence(ext)
        assert state == "known"
        assert f"fs:other/{HOST}" not in principals
        assert not await _stranger_sees(rig, ext)
        path.chmod(0o644)
        await rig.sync()
        assert await _stranger_sees(rig, ext)
