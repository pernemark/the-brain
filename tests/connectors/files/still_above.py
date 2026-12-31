"""What lies above a test's own directories stands still (``docs/work/M12-120.md`` decision 1).

The last look of an access read compares the ``ctime`` of every directory from ``/`` down, and
``/tmp`` moves whenever any process makes a file there. So the ``fstat`` that ``local_access`` sees
of a directory above a test's own gives the times of the first look in that test. Every other fact,
and every directory and file of the test itself, stays real. Only ``local_access.syscall`` is
wrapped, so a test may still replace the ``os`` it uses.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from brain.connectors.files import local_access, local_fs


class StillAbove:
    def __init__(self) -> None:
        self._above: set[tuple[int, int]] = set()
        self._first: dict[tuple[int, int], tuple[int, int]] = {}

    def above(self, own: Path) -> None:
        """Every directory above ``own``, a test's own directory, stands still."""
        for parent in own.resolve().parents:
            status = os.stat(parent)
            self._above.add((status.st_dev, status.st_ino))

    def seen(self, status: Any) -> Any:
        key = (status.st_dev, status.st_ino)
        if key not in self._above:
            return status
        mtime, ctime = self._first.setdefault(key, (status.st_mtime_ns, status.st_ctime_ns))
        facts = {n: getattr(status, n) for n in dir(status) if n.startswith("st_")}
        return SimpleNamespace(**{**facts, "st_mtime_ns": mtime, "st_ctime_ns": ctime})


def hold_still(monkeypatch: pytest.MonkeyPatch) -> StillAbove:
    """Wrap the system calls of ``local_access``; :meth:`StillAbove.above` says what holds."""
    still = StillAbove()
    real = local_fs.syscall

    def syscall(call: Callable[..., Any], *args: object, **kwargs: object) -> Any:
        found = real(call, *args, **kwargs)
        return still.seen(found) if hasattr(found, "st_ino") else found

    monkeypatch.setattr(local_access, "syscall", syscall)
    return still
