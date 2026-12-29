"""``permissions_of`` in a reconcile through the real engine, on PostgreSQL and the stand-in
(``docs/work/M12-73.md`` criterion 8; D5, D13). Visibility is asked of ``brain.permissions``.
Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector
from brain.connectors.files.smb_paths import DESCRIBE
from brain.core.connector_api import ItemRef, PermissionEvidence, Source
from tests.connectors.files import smb_support
from tests.connectors.files.group_seam import Groups
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea
from tests.connectors.files.test_smb_group_engine import _sees, _smb_rig, area, engine_url

__all__ = ["area", "engine_url"]  # fixtures
pytestmark = pytest.mark.anyio
FILES = ("a", "d/a", "d/b", "z/last")


class Calls:
    """The engine's calls for permissions, single ones by the path asked for."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.groups: list[int] = []
        self.singles: list[str | None] = []
        single, group = FileShareConnector.permissions, FileShareConnector.permissions_of

        async def one(connector: Any, source: Source, ref: ItemRef) -> PermissionEvidence:
            self.singles.append(ref.path)
            return await single(connector, source, ref)

        async def several(connector: Any, source: Source, refs: tuple[ItemRef, ...]) -> Any:
            self.groups.append(len(refs))
            return await group(connector, source, refs)

        monkeypatch.setattr(FileShareConnector, "permissions", one)
        monkeypatch.setattr(FileShareConnector, "permissions_of", several)


def _tree(area: NtArea) -> dict[str, str]:
    for directory in ("d", "z"):
        area.directory(directory)
    for name in FILES:
        area.file(name)
    return {name: area.external_id(name) for name in FILES}


async def test_a_directory_narrowed_during_the_group_of_a_reconcile(
    engine_url: str, tmp_path: Path, area: NtArea, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = _tree(area)
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        for ext in ids.values():
            assert await _sees(rig, ext, EVERYONE)
        calls = Calls(monkeypatch)
        groups = Groups(monkeypatch, smb_support.count_wires(monkeypatch))
        groups.when("\\z\\last", DESCRIBE, lambda: area.grant("d", GROUP))
        await rig.reconcile()
        # The two files below ``d`` name somebody new: they are read a second time, together
        # (M12-104).
        assert (calls.groups, calls.singles) == ([len(FILES), 2], [])
        assert False in groups.confirmed  # the second read is a later group, confirmed
        for name, ext in ids.items():
            assert await _sees(rig, ext, EVERYONE) is not name.startswith("d/"), name
            assert await _sees(rig, ext, GROUP) is name.startswith("d/"), name


async def test_a_connection_lost_in_the_middle_hides_nothing(
    engine_url: str, tmp_path: Path, area: NtArea, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The call answers for nobody, and the engine then asks for each file by itself, once. One
    file's rights are narrowed at that moment: the narrowed ones are stored."""
    ids = _tree(area)
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        before = {name: len(await rig.evidence_rows(ext)) for name, ext in ids.items()}
        calls = Calls(monkeypatch)
        groups = Groups(monkeypatch, smb_support.count_wires(monkeypatch))

        def lost() -> None:
            area.grant("a", GROUP)
            groups.wires.opened[-1].inner.abort()

        groups.when("\\d\\b", DESCRIBE, lost)
        await rig.reconcile()
        assert calls.groups == [len(FILES)]
        # ``a`` names somebody new and is not read a second time (M12-104): a read by itself
        # over SMB is a confirmed group of one and says ``at_one_moment`` (M12-105).
        assert sorted(str(path) for path in calls.singles) == sorted(FILES)
        for name, ext in ids.items():
            rows = await rig.evidence_rows(ext)
            assert {status for status, _, _ in rows[before[name] - 1 :]} == {"known"}
            assert await _sees(rig, ext, EVERYONE) is (name != "a"), name
            assert await _sees(rig, ext, GROUP) is (name == "a"), name
