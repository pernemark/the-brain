"""A directory that is closed after one permissions read has passed it, before a directory below
it is opened, lets nobody in: the read saw both open, and at no moment both were
(``docs/work/M12-104.md`` criterion 2), on a local share and over SMB, a file read alone, over the
real ``sync`` and ``reconcile``. Synthetic trees only."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import local_access, smb_facts
from brain.connectors.files.connector import FileShareConnector
from tests.connectors.files import smb_support
from tests.connectors.files.engine_rig import files_rig
from tests.connectors.files.nt_encode import EVERYONE
from tests.connectors.files.smb_nt import GROUP, NtArea, nt_area
from tests.connectors.files.support import file_id, needs_known_evidence, umask_zero, write
from tests.connectors.files.test_access_race_engine import _stranger_sees, engine_url
from tests.connectors.files.test_smb_group_engine import _sees, _smb_rig

__all__ = ["engine_url"]

pytestmark = pytest.mark.anyio

HANDLERS = ("sync", "reconcile")


class Once:
    """``action`` once, right after the first read of the directory with inode ``inode`` that a
    permissions read makes (a sync reads access facts elsewhere too)."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, inode: int, action: Callable[[], None]
    ) -> None:
        self.inode, self.action = inode, action
        self.done = self.asked = False
        self.words: list[bool] = []  # ``at_one_moment`` of the call in which ``action`` ran
        for name in ("permissions", "permissions_of"):
            monkeypatch.setattr(FileShareConnector, name, self._watched(name))

    def _watched(self, name: str) -> Callable[..., Any]:
        real = getattr(FileShareConnector, name)

        async def watched(connector: FileShareConnector, *args: Any) -> Any:
            self.asked = True
            before = self.done
            try:
                found = await real(connector, *args)
            finally:
                self.asked = False
            if self.done and not before:  # ``docs/work/M12-105.md`` criterion 5
                answers = getattr(found, "answers", None)
                evidence = [found] if answers is None else [a.evidence for a in answers]
                self.words += [e.at_one_moment for e in evidence if e is not None]
            return found

        return watched

    def after(self, read: int) -> None:
        if self.asked and read == self.inode and not self.done:
            self.done = True
            self.action()


@pytest.mark.parametrize("handler", HANDLERS)
async def test_a_local_share(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, handler: str
) -> None:
    needs_known_evidence()
    with umask_zero():
        path = write(open_root, "a/b/f.txt", b"synthetic text")
        path.chmod(0o644)
        above, below = path.parent.parent, path.parent
        above.chmod(0o755)
        below.chmod(0o700)
    ext = file_id(path)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        assert not await _stranger_sees(rig, ext)
        if handler == "sync":
            path.write_bytes(b"synthetic text, edited")

        def close_then_open() -> None:
            above.chmod(0o700)
            below.chmod(0o755)

        step = Once(monkeypatch, os.stat(above).st_ino, close_then_open)
        real = local_access.read_node

        def read_node(fd: int, kind: str) -> Any:
            found = real(fd, kind)
            step.after(found[1].st_ino)
            return found

        monkeypatch.setattr(local_access, "read_node", read_node)
        await (rig.sync() if handler == "sync" else rig.reconcile())
        assert step.done
        assert step.words == [False]
        assert not await _stranger_sees(rig, ext)
        await rig.sync()
        await rig.reconcile()
        assert not await _stranger_sees(rig, ext)


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"o-{uuid.uuid4().hex[:12]}") as made:
        yield made


@pytest.mark.parametrize("handler", HANDLERS)
async def test_an_smb_share(
    engine_url: str,
    tmp_path: Path,
    area: NtArea,
    monkeypatch: pytest.MonkeyPatch,
    handler: str,
) -> None:
    area.directory("a")
    area.directory("a/b", GROUP)
    area.file("a/b/f")
    ext = area.external_id("a/b/f")
    async with _smb_rig(engine_url, area, tmp_path / "secrets", monkeypatch) as rig:
        await rig.sync()
        await rig.reconcile()
        assert await _sees(rig, ext, GROUP)
        assert not await _sees(rig, ext, EVERYONE)
        if handler == "sync":
            area.writer.file("a/b/f", b"synthetic, edited")

        def close_then_open() -> None:
            area.grant("a", GROUP)
            area.grant("a/b", EVERYONE)

        step = Once(monkeypatch, os.stat(area.root / "a").st_ino, close_then_open)
        real = smb_facts._described

        def described(*args: Any) -> Any:
            found = real(*args)
            step.after(found[0].index)
            return found

        monkeypatch.setattr(smb_facts, "_described", described)
        await (rig.sync() if handler == "sync" else rig.reconcile())
        assert step.done
        assert step.words == [False]
        assert not await _sees(rig, ext, EVERYONE)
        await rig.sync()
        await rig.reconcile()
        assert not await _sees(rig, ext, EVERYONE)
