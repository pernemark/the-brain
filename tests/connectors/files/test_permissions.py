"""``permissions`` reports no evidence in this item (``docs/work/M04-6.md`` criterion 12, D5)."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.connectors.files import support
from tests.connectors.files.support import file_id, write

from brain.connectors.files import FileShareConnector, local_fs, local_read
from brain.core.connector_api import ItemRef, PermissionUnknown

pytestmark = pytest.mark.anyio


async def test_always_unknown(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    readable = write(root, "readable.txt")
    world = write(root, "world.txt")
    world.chmod(0o644)
    (root).chmod(0o755)

    def no_io(*args: object, **kwargs: object) -> None:
        raise AssertionError("permissions does no I/O")

    monkeypatch.setattr(local_fs, "list_directory", no_io)
    monkeypatch.setattr(local_read, "read_file", no_io)
    refs = [
        ItemRef(file_id(readable), "readable.txt"),
        ItemRef(file_id(world), "world.txt"),
        ItemRef(file_id(world)),
        ItemRef("fid:999999999", "missing.txt"),
        ItemRef("not-an-id", "x"),
    ]
    sources = [support.source(root), support.source(root, backend="smb")]
    for src in sources:
        for ref in refs:
            with pytest.raises(PermissionUnknown) as raised:
                await FileShareConnector().permissions(src, ref)
            assert str(raised.value) == "the file share connector reports no permission evidence"
            assert raised.value.__context__ is None
            with pytest.raises(PermissionUnknown):
                await support.checked_connector().permissions(src, ref)
