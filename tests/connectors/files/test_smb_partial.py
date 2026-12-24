"""``partial`` over SMB (``docs/work/M12-44.md`` criteria 1 and 6): a directory over the entry
limit, and a pass whose group of files is done again (``docs/work/M04-25.md``). Synthetic trees
only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest

from brain.connectors.files import backend
from brain.connectors.files.smb_paths import DESCRIBE
from tests.connectors.files import smb_support, support
from tests.connectors.files.group_seam import Groups
from tests.connectors.files.nt_encode import allow
from tests.connectors.files.smb_nt import FULL, GROUP, TRAVERSE, NtArea, nt_area
from tests.connectors.files.smb_support import Wires

pytestmark = pytest.mark.anyio


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"p-{uuid.uuid4().hex[:12]}") as made:
        for directory in ("in", "in/big", *(f"in/big/{index}" for index in range(6))):
            made.directory(directory)
        made.file("in/top")
        yield made


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


@pytest.mark.parametrize("limit", [5, 6], ids=["over the limit", "within it"])
async def test_a_directory_over_the_entry_limit(
    area: NtArea, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    monkeypatch.setattr(backend, "MAX_DIRECTORY_ENTRIES", limit)
    src = smb_support.smb_source(area.stand, f"{area.name}/in")
    assert (await support.discover(src, guard=False)).partial is (limit == 5)
    batch = await support.changes(src, None, guard=False)
    assert batch.partial is (limit == 5)


async def test_a_group_done_again_keeps_the_flag(
    area: NtArea, monkeypatch: pytest.MonkeyPatch, wires: Wires
) -> None:
    monkeypatch.setattr(backend, "MAX_DIRECTORY_ENTRIES", 5)
    groups = Groups(monkeypatch, wires)
    src = smb_support.smb_source(area.stand, f"{area.name}/in")
    narrowed = [allow(area.account, FULL), allow(GROUP, TRAVERSE)]
    groups.when("\\in\\top", DESCRIBE, lambda: area.writer.set_dacl("in", narrowed))
    batch = await support.changes(src, None, guard=False)
    assert groups.confirmed == [False]
    assert batch.partial
