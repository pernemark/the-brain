"""A seam over the SMB backend's groups (``docs/work/M04-25.md``): it knows whether a request falls
in a group's first try, in its confirmation or outside both, and forces a race at a chosen request.

:class:`Groups` keeps what the confirmation of each group said (one that asked the server for
nothing is left out). :func:`without_cache` turns the
groups off, so every call works as it does for a single item. Synthetic trees only.
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import checkpoint_policy, evidence_read, smb_wire
from brain.connectors.files.evidence_read import Read
from brain.connectors.files.smb_backend import SmbBackend
from brain.core.connector_api import Change, Checkpoint, Source
from tests.connectors.files import support
from tests.connectors.files.smb_support import Wires

Action = Callable[[], object]
GROUP, CONFIRM, NONE = "group", "confirm", "none"
FIXED_TIME = 133_000_000_000_000_000


class Groups:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, wires: Wires) -> None:
        self.phase = NONE
        self.wires = wires
        self.confirmed: list[bool] = []
        self.before_confirm: list[Action] = []  # each runs once
        self.after_confirm: list[Action] = []  # each runs once
        self._asked = 0  # requests of the running group's first try
        self._rules: list[tuple[str, str, int, Action, list[int]]] = []
        wires.hooks.append(self._hook)
        begin, end = SmbBackend.begin_group, SmbBackend.end_group

        async def begin_group(backend: SmbBackend) -> None:
            await begin(backend)
            self.phase, self._asked = GROUP, 0

        async def end_group(backend: SmbBackend, confirm: bool = True) -> bool:
            while confirm and self.before_confirm:
                self.before_confirm.pop(0)()
            self.phase = CONFIRM
            try:
                confirmed = await end(backend, confirm)
            finally:
                self.phase = NONE
            if confirm and self._asked:
                self.confirmed.append(confirmed)
            while self.after_confirm:
                self.after_confirm.pop(0)()
            return confirmed

        monkeypatch.setattr(SmbBackend, "begin_group", begin_group)
        monkeypatch.setattr(SmbBackend, "end_group", end_group)

    def when(
        self, end: str, access: int, action: Action, *, nth: int = 1, phase: str = GROUP
    ) -> None:
        """Run ``action`` once, before the ``nth`` CREATE in ``phase`` of a path that ends in
        ``end`` (``\\``-joined) asking for ``access``."""
        self._rules.append((phase, end, access, action, [nth]))

    def _hook(self, name: str, args: tuple[Any, ...]) -> None:
        self._asked += self.phase == GROUP
        if name != "create":
            return
        for phase, end, access, action, left in self._rules:
            if phase != self.phase or args[1] != access or not str(args[0]).endswith(end):
                continue
            left[0] -= 1
            if left[0] == 0:
                action()


def without_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    async def begin_group(_backend: SmbBackend) -> None:
        return None

    async def end_group(_backend: SmbBackend, confirm: bool = True) -> bool:
        return True

    monkeypatch.setattr(SmbBackend, "begin_group", begin_group)
    monkeypatch.setattr(SmbBackend, "end_group", end_group)


def hold_change_time(wires: Wires) -> None:
    """Every handle reports the same ``ChangeTime``: a server that does not move it."""

    def held(name: str, args: tuple[Any, ...], result: Any) -> Any:
        if name == "query_info" and args[1:3] == (smb_wire.INFO_FILE, smb_wire.FILE_BASIC):
            changed = bytearray(result)
            struct.pack_into("<Q", changed, 24, FIXED_TIME)
            return bytes(changed)
        return result

    wires.afters.append(held)


def stir(directory: Path) -> None:
    """An entry made and removed again: only the directory's times move."""
    made = directory / "zz-stirred"
    made.mkdir()
    made.rmdir()


class Evidence:
    """The evidence reads of a call, the last one of each path."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reads: dict[str, Read] = {}
        read = evidence_read.read

        async def recorded(backend: Any, config: Any, names: tuple[str, ...], file_id: int) -> Read:
            found = await read(backend, config, names, file_id)
            self.reads["/".join(names)] = found
            return found

        monkeypatch.setattr(evidence_read, "read", recorded)

    def take(self) -> dict[str, frozenset[str] | None]:
        found, self.reads = {p: r.principals for p, r in self.reads.items()}, {}
        return found


async def to_sweep(src: Source, checkpoint: Checkpoint | None) -> tuple[list[Change], Checkpoint]:
    """The walk of one pass: its changes and the checkpoint its sweep starts from."""
    found: list[Change] = []
    while True:
        batch = await support.changes(src, checkpoint, guard=False)
        found += batch.changes
        checkpoint = batch.next_checkpoint
        state = checkpoint_policy.parse(checkpoint.value)
        assert state is not None
        if state.phase == checkpoint_policy.SWEEP:
            return found, checkpoint


def kinds(changes: Any) -> dict[str, str]:
    found = {change.external_id: change.kind for change in changes}
    assert len(found) == len(changes)
    return found
