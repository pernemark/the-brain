"""An entry of a share on another mount, through the real engine on PostgreSQL
(``docs/work/M04-21.md`` criterion 1 and amendment item 5): what lies below such a directory never
becomes an item, and a known file whose mount id differs or cannot be read is deleted, so its
earlier evidence ends (D5). ``mount_seam`` gives the mount id. Synthetic trees only.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files.engine_rig import files_rig, kinds
from tests.connectors.files.mount_seam import OTHER_IDS, OTHER_NAMES, MountSeam
from tests.connectors.files.support import file_id, needs_known_evidence, umask_zero, write
from tests.core.engine_support import Rig

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-BELOW.txt"
other_mounts = pytest.mark.parametrize("other", OTHER_IDS, ids=OTHER_NAMES)


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


async def _live(rig: Rig) -> set[str]:
    rows = await rig.rows(
        "SELECT path FROM assets WHERE source_id = %s AND deleted_at IS NULL", rig.source_id
    )
    return {row[0] for row in rows}


async def _every_path(rig: Rig) -> str:
    return repr(await rig.rows("SELECT * FROM assets WHERE source_id = %s", rig.source_id))


@other_mounts
async def test_nothing_below_another_mount_becomes_an_item(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, other: int | None
) -> None:
    write(open_root, "a.txt", b"a")
    write(open_root, f"sub/{CANARY}", b"LEAK-CANARY")
    MountSeam(monkeypatch).put(open_root / "sub", other)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        assert await _live(rig) == {"a.txt"}
        await rig.reconcile()
        assert "a.txt" in await _live(rig)
        assert CANARY not in await _every_path(rig)


@other_mounts
async def test_a_known_file_then_another_mount(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, other: int | None
) -> None:
    needs_known_evidence()
    with umask_zero():
        path = write(open_root, "f.txt", b"synthetic")
        path.chmod(0o644)
        write(open_root, "g.txt", b"stays").chmod(0o644)
    ext = file_id(path)
    seam = MountSeam(monkeypatch)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        assert (await rig.current_evidence(ext))[0] == "known"
        seam.put(path, other)
        await rig.sync()
        assert await kinds(rig, ext) == ["added", "deleted"]
        assert await _live(rig) == {"g.txt"}
        await rig.sync()
        assert await kinds(rig, ext) == ["added", "deleted"]
        seam.ids.clear()
        await rig.sync()
        assert (await kinds(rig, ext))[2:] == ["restored"]  # the engine's word for the ``added``
        assert (await rig.current_evidence(ext))[0] == "known"
        assert await _live(rig) == {"f.txt", "g.txt"}
