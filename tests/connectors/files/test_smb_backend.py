"""The backend conformance suite against the SMB stand-in (``docs/work/M04-20.md`` criteria 5 and
6, decision 15).

The writer builds the fixture tree host-side in ``BRAIN_TEST_SMB_SHARE_DIR`` (files, directories,
symbolic links, FIFOs and hard links); the source's ``share_path`` names the test's own directory,
and the escape fixtures point at a sibling directory that holds the outside canary.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractAsyncContextManager

import pytest

from brain.connectors.files.backend import (
    NodeAccess,
    NtNodeAccess,
    ShareBackend,
    Unreadable,
    Vanished,
    open_backend,
)
from tests.connectors.files import smb_support
from tests.connectors.files.backend_conformance import BackendConformance, ShareUnderTest
from tests.connectors.files.smb_support import Area, HostWriter, Wires
from tests.connectors.files.support import OUTSIDE_CANARY, OUTSIDE_NAME

pytestmark = pytest.mark.anyio


@pytest.fixture
def area() -> Iterator[Area]:
    yield from smb_support.area_fixture()


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    return smb_support.count_wires(monkeypatch)


def node_key(node: NodeAccess | NtNodeAccess) -> object:
    assert type(node) is NtNodeAccess
    return (node.kind, node.file_id)


def smb_share(area: Area, wires: Wires) -> ShareUnderTest:
    src = smb_support.smb_source(area.stand, area.name)

    def opened() -> AbstractAsyncContextManager[ShareBackend]:
        return open_backend(src)

    def chain() -> tuple[object, ...]:
        return (
            ("directory", smb_support.inode(area.stand.share_dir)),
            ("directory", smb_support.inode(area.root)),
        )

    return ShareUnderTest(
        writer=HostWriter(area.root),
        open=opened,
        handles=smb_support.handles,
        outside_dir=f"../{area.outside_name}",
        outside_file=f"../{area.outside_name}/{OUTSIDE_NAME}",
        canary=OUTSIDE_CANARY,
        escape_dir=f"../{area.outside_name}",
        escape_file=f"../{area.outside_name}/{OUTSIDE_NAME}",
        escape_file_id=smb_support.inode(area.outside / OUTSIDE_NAME),
        can_deny=True,
        node_key=node_key,
        root_chain=chain,
        operations=wires.total,
        # Samba with ``follow symlinks = no`` lists no symbolic link, and without the SMB3 POSIX
        # extensions it may report a FIFO as a plain file that it refuses to open for reading.
        links_listed=False,
        fifo_kinds=frozenset({"special", "symlink", "file"}),
        fifo_refusals=(Vanished, Unreadable),
    )


class TestSmbBackend(BackendConformance):
    @pytest.fixture
    def share(self, area: Area, wires: Wires) -> ShareUnderTest:
        return smb_share(area, wires)
