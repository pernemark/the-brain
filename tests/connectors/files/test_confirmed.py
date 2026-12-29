"""A file that is cleaned and then opened between the read of its content and of its permissions is
not given to the new readers with the old text (``docs/work/M12-100.md`` criterion 3), alone and
in a group, over the real ``sync`` and ``reconcile``. Synthetic trees only."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from brain.connectors.files.connector import FileShareConnector
from tests.connectors.files.engine_rig import HOST, files_rig
from tests.connectors.files.moved_scene import FAILURES, moved_and_not_fetched
from tests.connectors.files.support import file_id, needs_known_evidence, umask_zero, write
from tests.connectors.files.test_access_race_engine import _stranger_sees, engine_url
from tests.connectors.opened_between import before_permissions
from tests.core.engine_support import Rig

__all__ = ["engine_url"]

pytestmark = pytest.mark.anyio


async def text_of(rig: Rig, ext: str) -> bytes:
    found = await rig.one(
        "SELECT r.content_hash FROM assets a JOIN asset_revisions r "
        "ON r.id = a.current_revision_id WHERE a.source_id = %s AND a.external_id = %s",
        rig.source_id,
        ext,
    )
    return await rig.store.get(found)


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
@pytest.mark.parametrize("others", [0, 3], ids=["alone", "in a group"])
async def test_cleaned_and_opened_between(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, handler: str, others: int
) -> None:
    needs_known_evidence()
    with umask_zero():
        path = write(open_root, "d/f.txt", b"text with the SECRET")
        path.chmod(0o600)
        path.parent.chmod(0o755)
        for n in range(others):
            write(open_root, f"d/other{n}.txt", b"beside").chmod(0o600)
    ext = file_id(path)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        assert not await _stranger_sees(rig, ext)
        if handler == "sync":
            path.write_bytes(b"text with the SECRET, edited")

        def clean_and_open() -> None:
            path.write_bytes(b"clean text")
            path.chmod(0o644)

        done = before_permissions(monkeypatch, FileShareConnector, clean_and_open)
        await (rig.sync() if handler == "sync" else rig.reconcile())
        assert done
        if await _stranger_sees(rig, ext):
            assert await text_of(rig, ext) == b"clean text"
        await rig.sync()
        await rig.reconcile()
        assert await _stranger_sees(rig, ext)
        assert await text_of(rig, ext) == b"clean text"


@pytest.mark.parametrize("why", FAILURES)
@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_moved_out_of_a_closed_folder_and_not_fetched(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, handler: str, why: str
) -> None:
    """Amendment, point 7: the new readers never get the file with the name of the closed folder."""
    needs_known_evidence()
    with umask_zero():
        path = write(open_root, "closed/f.txt", b"synthetic text")
        path.chmod(0o644)
        path.parent.chmod(0o700)
        (open_root / "shared").mkdir()
        (open_root / "shared").chmod(0o755)
    ext = file_id(path)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await moved_and_not_fetched(
            rig,
            FileShareConnector,
            monkeypatch,
            ext=ext,
            move=lambda: path.rename(open_root / "shared" / "g.txt"),
            former=(f"fs:uid/{HOST}/{os.getuid()}", f"fs:other/{HOST}"),
            new=(f"fs:uid/{HOST}/4242", f"fs:other/{HOST}"),
            handler=handler,
            why=why,
        )
