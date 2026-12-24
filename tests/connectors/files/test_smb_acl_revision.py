"""Access lists of revision 3 on the stand-in (``docs/work/M12-49.md`` criteria 1, 3 and 5; D5).

Samba's ``smbcacls`` makes such lists; here the test-side writer does, since the tool is not on the
test's side of the share. The server stores the revision and every entry type used here and gives
them back as written, so nothing is simulated. In the engine tests visibility is asked of
``brain.permissions``, on PostgreSQL. Synthetic data only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from smbprotocol.exceptions import AccessDenied

from brain.connectors.files import FileShareConnector, sd_calc
from brain.connectors.files.backend import Unreadable, open_backend
from brain.core.connector_api import ItemRef, PermissionUnknown, Source
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.connectors.files import nt_encode as nt
from tests.connectors.files import smb_support, support
from tests.connectors.files.engine_rig import kinds
from tests.connectors.files.group_seam import Evidence
from tests.connectors.files.nt_encode import EVERYONE, allow, deny
from tests.connectors.files.smb_nt import (
    FILE_READ,
    FULL,
    GROUP,
    OTHER_GROUP,
    NtArea,
    nt_area,
    principal,
)
from tests.connectors.files.test_smb_group_engine import _sees, _smb_rig

pytestmark = pytest.mark.anyio
COMPOUND = 0x04


@pytest.fixture
def engine_url() -> Iterator[str]:
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
def area() -> Iterator[NtArea]:
    """An area whose own list, and every list granted in it, has revision 3."""
    with nt_area(smb_support.stand_in(), f"r-{uuid.uuid4().hex[:12]}") as made:
        made.revision = 3
        made.grant("", EVERYONE)
        yield made


def _tree(area: NtArea) -> dict[str, frozenset[str]]:
    """A tree of lists of revision 3, and each file's evidence."""
    me = principal(area.account)
    area.file("open")
    area.file("group", GROUP)
    area.directory("d", GROUP)
    area.file("d/inner")
    for path in ("", "open", "group", "d", "d/inner"):
        assert nt.revision_of(area.writer.descriptor(path)) == 3, path
    of_group = frozenset({me, principal(GROUP)})
    return {"open": area.everyone, "group": of_group, "d/inner": of_group}


async def _permissions(src: Source, area: NtArea, path: str) -> frozenset[str]:
    ref = ItemRef(area.external_id(path), path)
    return frozenset((await FileShareConnector().permissions(src, ref)).principal_strings())


def _with_entry_of_type(area: NtArea, path: str, kind: int) -> None:
    """A list that lets the account and everyone read, and one more entry, of type ``kind``."""
    more = [nt.Ace(kind, 0, FILE_READ, EVERYONE)]
    area.grant(path, EVERYONE, more=more)
    stored = area.writer.descriptor(path)
    assert nt.revision_of(stored) == area.revision
    assert nt.ace(more[0]) in stored


async def test_the_evidence_of_a_pass_and_of_permissions(
    area: NtArea, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _tree(area)
    src = area.source()
    evidence = Evidence(monkeypatch)
    batch = await support.changes(src, None)
    assert {str(c.path) for c in batch.changes} == set(expected)
    assert evidence.take() == expected
    for path, wanted in expected.items():
        assert await _permissions(src, area, path) == wanted, path


async def test_a_subject_with_the_right_sees_the_files(
    engine_url: str, tmp_path: Path, area: NtArea, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = {path: area.external_id(path) for path in _tree(area)}
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        for path, ext in ids.items():
            assert await _sees(rig, ext, GROUP) == (path != "open")
            assert await _sees(rig, ext, EVERYONE) == (path == "open")
            assert not await _sees(rig, ext, OTHER_GROUP)
        area.grant("open", GROUP)
        await rig.sync()
        assert not await _sees(rig, ids["open"], EVERYONE)
        assert await _sees(rig, ids["open"], GROUP)


@pytest.mark.parametrize("revision", [2, 3, 4])
async def test_a_compound_entry_hides_the_file(
    engine_url: str,
    tmp_path: Path,
    area: NtArea,
    monkeypatch: pytest.MonkeyPatch,
    revision: int,
) -> None:
    """On a file nobody has seen yet, on one that everyone saw, and on a directory."""
    area.revision = revision
    area.grant("", EVERYONE)
    area.directory("d")
    for path in ("new", "seen", "d/below", "beside"):
        area.file(path)
    _with_entry_of_type(area, "new", COMPOUND)
    ids = {path: area.external_id(path) for path in ("new", "seen", "d/below", "beside")}
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        seen = [path for path, ext in ids.items() if await _sees(rig, ext, EVERYONE)]
        assert seen == ["seen", "d/below", "beside"]
        for path in ("seen", "d"):
            _with_entry_of_type(area, path, COMPOUND)
        await rig.sync()
        for path in ("new", "seen", "d/below"):
            for sid in (EVERYONE, area.account, GROUP):
                assert not await _sees(rig, ids[path], sid), (path, sid)
            with pytest.raises(PermissionUnknown):
                await _permissions(area.source(), area, path)
        assert await _sees(rig, ids["beside"], EVERYONE)
        assert await kinds(rig, ids["beside"]) == ["added"]


@pytest.mark.parametrize("revision", [2, 3])
async def test_the_server_honours_the_list(area: NtArea, revision: int) -> None:
    """For the account: allowed by an allow entry, refused by a deny entry before it, and refused
    without an entry; to the test-side writer and to the backend."""
    lists = {
        "allowed": [allow(area.account, FULL)],
        "denied": [deny(area.account, 0x1), allow(area.account, FULL)],
        "without": [allow(GROUP, FULL)],
        "empty": [],
    }
    for name, aces in lists.items():
        area.writer.file(name)
        area.writer.set_dacl(name, aces, revision)
        stored = sd_calc.parse(nt.with_revision(area.writer.descriptor(name), 2))
        assert stored is not None
        assert [(a.type, a.mask, a.sid) for a in stored.dacl] == [
            (a.type, a.mask, a.sid) for a in aces
        ]
        assert nt.revision_of(area.writer.descriptor(name)) == revision
    async with open_backend(area.source()) as backend:
        assert area.writer.read("allowed") == b"synthetic"
        number = int(area.external_id("allowed").removeprefix("fid:"))
        assert (await backend.read_file(("allowed",), number, 100)).content == b"synthetic"
        for name in ("denied", "without", "empty"):
            with pytest.raises(AccessDenied):
                area.writer.read(name)
            number = int(area.external_id(name).removeprefix("fid:"))
            with pytest.raises(Unreadable):
                await backend.read_file((name,), number, 100)
