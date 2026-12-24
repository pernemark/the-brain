"""Evidence that a reconcile stored outside the walk of an SMB share, through the real engine on
PostgreSQL and the stand-in (``docs/work/M04-26.md`` criteria 1, 6 and 7): the comparison is made
inside the group of a pass, on the directory facts read once for it. Synthetic data only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import sweep
from brain.connectors.files.backend import Entry, TooLarge
from brain.connectors.files.smb_backend import SmbBackend
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files import smb_support
from tests.connectors.files.engine_rig import kinds
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area, principal
from tests.connectors.files.stored_evidence_seam import Reports, sees
from tests.connectors.files.test_smb_group_engine import _smb_rig

pytestmark = pytest.mark.anyio


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"g-{uuid.uuid4().hex[:12]}") as made:
        yield made


def _only_the_sweep_lists_d(monkeypatch: pytest.MonkeyPatch) -> None:
    sweeping: list[bool] = []
    listed, page = SmbBackend.list_directory, sweep.sweep_page

    async def list_directory(share: SmbBackend, path: tuple[str, ...]) -> tuple[Entry, ...]:
        if path == ("d",) and not sweeping:
            raise TooLarge
        return await listed(share, path)

    async def sweep_page(*args: Any) -> Any:
        sweeping.append(True)
        try:
            return await page(*args)
        finally:
            sweeping.pop()

    monkeypatch.setattr(SmbBackend, "list_directory", list_directory)
    monkeypatch.setattr(sweep, "sweep_page", sweep_page)


@pytest.mark.parametrize("incomplete", [False, True], ids=["walk", "sweep"])
async def test_a_directory_open_only_for_a_reconcile(
    engine_url: str,
    tmp_path: Path,
    area: NtArea,
    monkeypatch: pytest.MonkeyPatch,
    incomplete: bool,
) -> None:
    area.directory("d", GROUP)
    for name in ("d/a", "d/b", "z"):
        area.file(name)
    inside = [area.external_id(name) for name in ("d/a", "d/b")]
    beside = area.external_id("z")
    everyone, group = principal(EVERYONE), principal(GROUP)
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        assert not any([await sees(rig, ext, everyone) for ext in inside])
        area.grant("d", EVERYONE)
        await rig.reconcile()
        assert all([await sees(rig, ext, everyone) for ext in inside])
        area.grant("d", GROUP)
        if incomplete:
            _only_the_sweep_lists_d(monkeypatch)
        reports = Reports(monkeypatch)
        found = await reports.of(rig)
        assert {(c.kind, c.external_id) for c in found} == {("changed", ext) for ext in inside}
        for ext in inside:
            assert not await sees(rig, ext, everyone)
            assert await sees(rig, ext, group)
            assert await kinds(rig, ext) == ["added", "changed"]
        for _ in range(2):
            assert await reports.of(rig) == []
        assert await sees(rig, beside, everyone)
        assert await kinds(rig, beside) == ["added"]
