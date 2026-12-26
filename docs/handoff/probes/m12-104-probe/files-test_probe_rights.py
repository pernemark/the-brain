from __future__ import annotations
import os
from collections.abc import Iterator
from pathlib import Path
import pytest
from brain.connectors.files.smb_paths import DESCRIBE
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files import smb_support
from tests.connectors.files.access_race import Race
from tests.connectors.files.engine_rig import files_rig
from tests.connectors.files.group_seam import CONFIRM, NONE, Groups
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, OTHER_GROUP
from tests.connectors.files.support import file_id, umask_zero, write
from tests.connectors.files.test_access_race_engine import _stranger_sees
from tests.connectors.files.test_smb_group_engine import _sees, _smb_rig, area
from tests.connectors.files.test_smb_permissions_of_engine import Calls
__all__ = ["area"]
pytestmark = pytest.mark.anyio

@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url

async def test_local(engine_url, open_root: Path, monkeypatch):
    with umask_zero():
        path = write(open_root, "d/e/f.txt")
        path.chmod(0o644); path.parent.chmod(0o700); path.parent.parent.chmod(0o755)
    ext = file_id(path)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync(); await rig.reconcile()
        assert not await _stranger_sees(rig, ext)
        from brain.connectors.files import local_access
        real, ino, done = local_access.read_node, path.parent.stat().st_ino, []
        def read_node(fd, kind):
            if os.fstat(fd).st_ino == ino and not done:
                done.append(1); path.parent.parent.chmod(0o700); path.parent.chmod(0o755)
            return real(fd, kind)
        monkeypatch.setattr(local_access, "read_node", read_node)
        await rig.reconcile()
        print("RESULT let in:", await _stranger_sees(rig, ext), done, oct(path.parent.stat().st_mode), oct(path.parent.parent.stat().st_mode), await rig.current_evidence(ext))
        await rig.reconcile()
        print("RESULT next:", await _stranger_sees(rig, ext))

@pytest.mark.parametrize("phase", ["group", "single", "second try"])
async def test_smb(engine_url, tmp_path, area, monkeypatch, phase):
    area.directory("d"); area.directory("d/e", GROUP); area.file("d/e/f"); area.file("d/e/g")
    ids = [area.external_id("d/e/f"), area.external_id("d/e/g")]
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync(); await rig.reconcile()
        assert not any([await _sees(rig, e, EVERYONE) for e in ids])
        calls = Calls(monkeypatch)
        groups = Groups(monkeypatch, smb_support.count_wires(monkeypatch))
        def act():
            area.grant("d", GROUP); area.grant("d/e", EVERYONE)
        if phase == "group":
            groups.when("\\d\\e", DESCRIBE, act)
        elif phase == "second try":
            groups.when("\\d\\e\\g", DESCRIBE, lambda: area.grant("d/e", GROUP, OTHER_GROUP))
            groups.when("\\d\\e", DESCRIBE, act, phase=NONE)
        else:
            from brain.connectors.files import FileShareConnector
            from brain.core.connector_api import ConnectorError
            async def no(self, source, refs):
                raise ConnectorError("x")
            monkeypatch.setattr(FileShareConnector, "permissions_of", no)
            groups.when("\\d\\e", DESCRIBE, act, phase=NONE)
        await rig.reconcile()
        print(phase, "RESULT let in:", [await _sees(rig, e, EVERYONE) for e in ids], groups.confirmed, calls.groups, calls.singles)
        await rig.reconcile()
        print(phase, "RESULT next:", [await _sees(rig, e, EVERYONE) for e in ids])
