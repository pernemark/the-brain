"""A file share file over the size limit (``docs/work/M12-118.md`` criteria 3 and 4), over the real
``sync`` and ``reconcile``. Synthetic trees only."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from brain.connectors.files.connector import FileShareConnector
from tests.connectors.files.engine_rig import files_rig
from tests.connectors.files.support import file_id, needs_known_evidence, umask_zero, write
from tests.connectors.files.test_access_race_engine import _stranger_sees, engine_url
from tests.connectors.over_limit import not_under_its_earlier_name, seen_when_not_renamed
from tests.core.engine_support import Rig

__all__ = ["engine_url"]

pytestmark = pytest.mark.anyio
BIG = b"synthetic " * 100


def closed_file(root: Path) -> Path:
    with umask_zero():
        path = write(root, "d/old.txt", BIG)
        path.chmod(0o600)
        path.parent.chmod(0o755)
    return path


def stranger(rig: Rig, ext: str) -> Callable[[], Awaitable[bool]]:
    async def sees() -> bool:
        return await _stranger_sees(rig, ext)

    return sees


async def test_seen_when_not_renamed(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs_known_evidence()
    path = closed_file(open_root)
    ext = file_id(path)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await seen_when_not_renamed(rig, ext, stranger(rig, ext), lambda: path.chmod(0o644))


@pytest.mark.parametrize("handler", ["sync", "reconcile"])
async def test_not_under_its_earlier_name(
    engine_url: str, open_root: Path, monkeypatch: pytest.MonkeyPatch, handler: str
) -> None:
    needs_known_evidence()
    path = closed_file(open_root)
    new = path.with_name("new.txt")
    ext = file_id(path)
    async with files_rig(engine_url, open_root, monkeypatch) as rig:
        await not_under_its_earlier_name(
            rig,
            monkeypatch,
            FileShareConnector,
            handler,
            ext,
            stranger(rig, ext),
            lambda: (new if new.exists() else path).chmod(0o644),
            lambda: path.rename(new),
            lambda: os.utime(path, ns=(1, path.stat().st_mtime_ns + 5_000_000_000)),
        )
