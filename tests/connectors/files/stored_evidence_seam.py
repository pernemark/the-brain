"""Seams for evidence stored outside the walk (``docs/work/M04-26.md``): what each pass reports,
the worker's own ``/proc`` reads refused for the pass or for the engine, and the engine's own
``permissions`` read. Nothing depends on timing. Synthetic trees only.
"""

from __future__ import annotations

import errno
import os
from collections.abc import Callable
from types import ModuleType
from typing import Any

import psycopg
import pytest

from brain.connectors.files import FileShareConnector, local_access, local_proc, passes
from brain.connectors.files.backend import ItemAccess
from brain.connectors.files.local_fs import Root
from brain.core.connector_api import Change, EvidenceBatch, ItemRef, PermissionEvidence, Source
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from tests.connectors.files.walk_seam import Seam
from tests.core.engine_support import Rig
from tests.permissions.support import scope, user

PROC = {
    "mountinfo": local_proc.MOUNTINFO,
    "id map": local_proc.UID_MAP,
    "fdinfo": local_proc.FDINFO,
}
PASS, ENGINE = "pass", "engine"


async def sees(rig: Rig, ext: str, principal: str) -> bool:
    """Whether an account with only ``principal`` may see the item (``brain.permissions``)."""
    asset_id = (await rig.asset(ext))[0]
    subject = user("reader", principal)
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        decision = await evaluator.decide(
            conn,
            subject,
            scope(rig.source_id, principals=subject),
            asset_id,
            freshness=Freshness(30 * 86_400),
        )
    return decision.visible


class Reports:
    """What the passes report, before the engine sees it. Made after a ``Seam``, if there is one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._found: list[Change] = []
        changes = passes.changes

        async def recorded(*args: Any) -> Any:
            batch = await changes(*args)
            self._found += batch.changes
            return batch

        monkeypatch.setattr(passes, "changes", recorded)

    async def of(self, rig: Rig) -> list[Change]:
        """One sync; every change its pass reported."""
        self._found.clear()
        await rig.sync()
        return list(self._found)


class _Os:
    """The ``os`` of ``local_proc``; ``open`` asks the seam first."""

    def __init__(self, real: ModuleType, refused: Callable[[str], bool]) -> None:
        self._real = real
        self._refused = refused

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def open(self, path: str, flags: int) -> int:
        if self._refused(path):
            raise OSError(errno.EIO, "synthetic")
        return os.open(path, flags)


class Proc:
    """``/proc`` reads inside an access read of a file, refused while ``broken`` names them, for the
    readers in ``readers``. Of the ``fdinfo`` reads only the first (that of ``/``) is refused: the
    others also check that a node is on the root's mount, where an error is one of the backend."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, seam: Seam) -> None:
        self.broken: str | None = None
        self.readers: set[str] = {PASS}
        self.refused = 0
        self._seam = seam
        self._armed = False
        real = local_access.access

        def access(root: Root, names: tuple[str, ...], file_id: int) -> ItemAccess:
            self._armed = True
            try:
                return real(root, names, file_id)
            finally:
                self._armed = False

        monkeypatch.setattr(local_access, "access", access)
        monkeypatch.setattr(local_proc, "os", _Os(os, self._refuse))

    def _refuse(self, path: str) -> bool:
        if not self._armed or self.broken is None or not path.startswith(PROC[self.broken]):
            return False
        if (PASS if self._seam.running else ENGINE) not in self.readers:
            return False
        if self.broken == "fdinfo":
            self._armed = False
        self.refused += 1
        return True


class Engine(FileShareConnector):
    """The connector whose reads by name (the engine's own reads: ``permissions`` for one file,
    ``permissions_of`` for several) a test can surround."""

    def __init__(self) -> None:
        self.before: Callable[[], object] = lambda: None
        self.after: Callable[[], object] = lambda: None
        self.broken: set[str] = set()  # their read ends in an error that is not a refusal

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if item_ref.external_id in self.broken:
            raise RuntimeError("synthetic")
        self.before()
        try:
            return await super().permissions(source, item_ref)
        finally:
            self.after()

    async def permissions_of(self, source: Source, item_refs: tuple[ItemRef, ...]) -> EvidenceBatch:
        if any(ref.external_id in self.broken for ref in item_refs):
            raise RuntimeError("synthetic")  # the engine then asks for each file by itself
        self.before()
        try:
            return await super().permissions_of(source, item_refs)
        finally:
            self.after()
