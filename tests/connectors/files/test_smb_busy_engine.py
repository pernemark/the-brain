"""Rights narrowed while an entry is made in the directory of the file, during the read of that
directory's access facts, through the real engine on PostgreSQL and the stand-in
(``docs/work/M12-43.md`` criterion 5; D5, D13). Visibility is asked of ``brain.permissions``.
Synthetic data only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files import smb_support
from tests.connectors.files.busy_seam import Moving, in_reads
from tests.connectors.files.engine_rig import kinds
from tests.connectors.files.group_seam import CONFIRM, Groups
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area
from tests.connectors.files.test_smb_group_engine import _sees, _smb_rig

pytestmark = pytest.mark.anyio


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"y-{uuid.uuid4().hex[:12]}") as made:
        yield made


@pytest.mark.parametrize("narrowed", ["d/a", "d"], ids=["file", "directory"])
async def test_rights_narrowed_while_a_sibling_is_made(
    engine_url: str, tmp_path: Path, area: NtArea, monkeypatch: pytest.MonkeyPatch, narrowed: str
) -> None:
    """The directory moves in the first read on every handle of the sync but those of a
    confirmation; the first of these moves is the narrowing and the new sibling."""
    area.directory("d")
    for name in ("d/a", "d/b"):
        area.file(name)
    ids = {name: area.external_id(name) for name in ("d/a", "d/b")}
    done: list[str] = []

    def narrow() -> None:
        if not done:
            done.append(narrowed)
            area.grant(narrowed, GROUP)
            area.file("d/sibling")

    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        for ext in ids.values():
            assert await _sees(rig, ext, EVERYONE)
        groups = Groups(monkeypatch, smb_support.count_wires(monkeypatch))
        path = f"{area.name}\\d"
        # Before the third request: the descriptor of the first read was taken before it.
        moving = Moving(
            groups.wires, path, in_reads(1, 3), {3: narrow}, when=lambda: groups.phase != CONFIRM
        )
        await rig.sync()
        assert done == [narrowed]
        assert set(moving.asked) == {6}
        assert not await _sees(rig, ids["d/a"], EVERYONE)
        assert await _sees(rig, ids["d/a"], GROUP)
        assert await kinds(rig, ids["d/a"]) == ["added", "changed"]
        assert await _sees(rig, ids["d/b"], EVERYONE) is (narrowed == "d/a")
        assert await _sees(rig, ids["d/b"], GROUP) is (narrowed == "d")
