"""``still_gives`` of the file share for a file over the size limit, which is listed with a revision
of its metadata (``docs/work/M12-118.md`` criterion 8): a yes only for the file at the path with
exactly that revision, and none of its content is read. A local tree and the SMB stand-in.
Synthetic trees only."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, local_read
from brain.connectors.files.backend import BackendError, Unreadable
from brain.core.connector_api import ItemRef, Source
from tests.connectors.files import support
from tests.connectors.files.smb_nt import NtArea
from tests.connectors.files.smb_support import Wires
from tests.connectors.files.still_support import Share, given, ids
from tests.connectors.files.test_still_gives import BACKENDS, area, nt, share, wires

pytestmark = pytest.mark.anyio
__all__ = ["area", "nt", "share", "wires"]
LIMIT = 100
BIG = b"x" * 4000


async def listed(source: Source) -> dict[str, ItemRef]:
    """The refs as the listing gives them, by path."""
    found = await FileShareConnector().discover(source)
    return {item.ref.path: item.ref for item in found.items if item.ref.path is not None}


def _received(wires: Wires) -> int:
    return sum(1 for name, _args in wires.log() if name == "read")


@BACKENDS
async def test_the_same_file_over_the_limit_is_given_and_not_read(
    share: Share, wires: Wires, monkeypatch: pytest.MonkeyPatch
) -> None:
    share.file("d/big", BIG)
    ref = (await listed(share.source(LIMIT)))["d/big"]
    assert ref.source_revision is not None
    assert ref.source_revision.startswith("meta:")
    counted: list[int] = []
    real = os.read

    def counting(fd: int, size: int) -> bytes:
        of_the_file = os.readlink(f"/proc/self/fd/{fd}").endswith("/d/big")
        data = real(fd, size)
        if of_the_file:
            counted.append(len(data))
        return data

    monkeypatch.setattr(os, "read", counting)
    reads = _received(wires)
    assert await given(share.source(LIMIT), ref) == ids(ref)
    assert sum(counted) == 0
    assert _received(wires) == reads


@BACKENDS
async def test_a_file_that_is_not_as_listed_is_not_given(share: Share) -> None:
    names = ("good", "size", "time", "replaced", "deleted", "linked", "symlinked")
    for name in names:
        share.file(name, BIG)
    refs = await listed(share.source(LIMIT))
    root = share.root
    (root / "size").write_bytes(BIG + b"y")
    old = os.stat(root / "time")
    os.utime(root / "time", ns=(old.st_atime_ns, old.st_mtime_ns + 10_000_000_000))
    os.rename(root / "replaced", root / "replaced-was")
    share.file("replaced", BIG)
    os.unlink(root / "deleted")
    os.link(root / "linked", root / "linked-twice")
    os.rename(root / "symlinked", root / "symlinked-was")
    os.symlink("symlinked-was", root / "symlinked")
    assert await given(share.source(LIMIT), *(refs[n] for n in names)) == ids(refs["good"])
    # a limit the file is no longer over: the listing would give it a revision of its content
    assert await given(share.source(len(BIG)), refs["good"]) == set()


async def test_a_big_file_closed_to_the_platform_over_smb(nt: NtArea) -> None:
    for name in ("open", "closed"):
        nt.file(name, data=BIG)
    source = nt.source(limit=LIMIT)
    refs = await listed(source)
    nt.writer.set_dacl("closed", [])
    assert await given(source, refs["open"], refs["closed"]) == ids(refs["open"])


async def test_a_big_file_the_local_account_may_not_read(
    open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forced at the reading open: the tests may run as root, which no mode stops."""
    (open_root / "big").write_bytes(BIG)
    source = support.source(open_root, LIMIT)
    refs = await listed(source)
    assert await given(source, refs["big"]) == ids(refs["big"])

    def closed(*args: Any, **kwargs: Any) -> Any:
        raise Unreadable()

    monkeypatch.setattr(local_read, "reopen", closed)
    assert issubclass(Unreadable, BackendError)
    assert await given(source, refs["big"]) == set()
