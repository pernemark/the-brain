"""A directory exchanged while a group reads the files below it (``docs/work/M12-71.md`` criterion
3): no revision of what lies outside the root leaves ``discover`` or ``changes``, and what they
report is what a run without groups reports. Every race is forced at the wire (``group_seam``),
before the second file is opened for reading, against the stand-in. Synthetic trees only.
"""

from __future__ import annotations

import os
import struct
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import checkpoint_policy, scan_calc, smb_backend
from brain.connectors.files import smb_wire as w
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.smb_backend import SmbBackend
from brain.connectors.files.smb_paths import READ
from brain.core.connector_api import Checkpoint, Source
from tests.connectors.files import smb_support, support
from tests.connectors.files.group_seam import Groups, to_sweep, without_cache
from tests.connectors.files.smb_support import Area, HostWriter

pytestmark = pytest.mark.anyio
TREE = ("in", "in/d", "in/d/g")  # the first directory of the path, one in the middle, the files'
OUTSIDE = b"LEAK-CANARY-OUTSIDE-THE-ROOT"
OUTSIDE_REVISION = scan_calc.sha256_revision(OUTSIDE)
# A silent junction that stays is not among them: nothing tells it, without groups either.
RACES = [
    *(pytest.param(k, False, id=f"{k}-stays") for k in ("directory", "link", "junction")),
    *(pytest.param(k, True, id=f"{k}-undone") for k in ("directory", "link", "junction", "silent")),
]
Found = list[tuple[str | None, ...]] | str


@dataclass
class Exchange:
    """The directory ``at`` leaves the root with everything below it. Its name is taken by

    - ``directory``: another one, into which its entries are moved, so each file is the same;
    - ``link``: a symbolic link to where it went, outside the root;
    - ``junction``: one the server follows there, and names where it leads;
    - ``silent``: the same, but every handle is named as it was asked for.

    Behind a link or a junction the file ``victim`` has its id and other bytes."""

    area: Area
    kind: str
    at: str
    victim: str = "b"
    follows: bool = False

    def __post_init__(self) -> None:
        self.here = self.area.root / self.at
        self.gone = self.area.outside / "moved"
        self.below = "g/" if self.at == "in/d" else "" if self.at == "in/d/g" else "d/g/"
        self.share = str(self.here.relative_to(self.area.stand.share_dir)).replace("/", "\\")
        self.target = f"{self.area.outside_name}\\moved"
        self.asked: dict[bytes, bool] = {}

    def _bytes(self, data: bytes) -> None:
        with open(self.gone / f"{self.below}{self.victim}", "r+b") as file:  # the same file
            file.truncate()
            file.write(data)

    def _entries(self, old: Path, new: Path) -> None:
        for name in os.listdir(old):
            os.rename(old / name, new / name)

    def do(self) -> None:
        os.rename(self.here, self.gone)
        if self.kind == "directory":
            self.here.mkdir()
            self.here.chmod(0o777)
            self._entries(self.gone, self.here)
            return
        self._bytes(OUTSIDE)
        if self.kind == "link":
            os.symlink(os.path.relpath(self.gone, self.here.parent), self.here)
        else:
            self.follows = True

    def undo(self) -> None:
        if self.kind == "directory":
            self._entries(self.here, self.gone)
            self.here.rmdir()
        else:
            self._bytes(b"synthetic")
            if self.kind == "link":
                self.here.unlink()
            self.follows = False
        os.rename(self.gone, self.here)

    def follow(self, name: str, args: tuple[Any, ...]) -> tuple[Any, ...]:
        """The server's part of a junction."""
        path = str(args[0]) if name == "create" else ""
        if self.follows and (path == self.share or path.startswith(self.share + "\\")):
            return (self.target + path[len(self.share) :], *args[1:])
        return args

    def name(self, name: str, args: tuple[Any, ...], result: Any) -> Any:
        """A handle beyond a silent junction is named as if the junction were a directory."""
        if self.kind != "silent" or name != "query_info" or args[1] != w.INFO_FILE:
            return result
        if args[2] not in (w.FILE_NORMALIZED_NAME, w.FILE_NAME):
            return result
        reported = result[4:].decode("utf-16-le").replace(self.target, self.share)
        changed: bytes = reported.encode("utf-16-le")
        return struct.pack("<I", len(changed)) + changed


@pytest.fixture
def area() -> Iterator[Area]:
    for made in smb_support.area_fixture():
        writer = HostWriter(made.root)
        for directory in TREE:
            writer.directory(directory)
        for name in ("in/d/g/a", "in/d/g/b", "in/top"):
            writer.file(name, b"synthetic")
        yield made


@pytest.fixture
def groups(monkeypatch: pytest.MonkeyPatch) -> Groups:
    monkeypatch.setattr(smb_backend, "CLOCK_MARGIN_NS", 0)
    return Groups(monkeypatch, smb_support.count_wires(monkeypatch))


async def _discover(src: Source) -> Callable[[], Awaitable[Any]]:
    async def call() -> list[tuple[str | None, ...]]:
        result = await support.discover(src, guard=False)
        return [
            (i.ref.path, i.ref.external_id, i.ref.source_revision, i.reason) for i in result.items
        ]

    return call


async def _changes(src: Source, checkpoint: Checkpoint | None) -> list[tuple[str | None, ...]]:
    batch = await support.changes(src, checkpoint, guard=False)
    return [(c.kind, c.external_id, c.path, c.source_revision) for c in batch.changes]


async def _walk(src: Source) -> Callable[[], Awaitable[Any]]:
    return lambda: _changes(src, None)


async def _bare_walk(src: Source) -> Callable[[], Awaitable[Any]]:
    """Without a ``principal_host`` nothing but the reads takes a directory from the group."""
    config = {key: value for key, value in src.config.items() if key != "principal_host"}
    bare = Source(
        src.id, "files", config, src.secrets, src.limits, fetcher=src.fetcher, known=src.known
    )
    return lambda: _changes(bare, None)


async def _sweep(src: Source) -> Callable[[], Awaitable[Any]]:
    """The sweep of an incomplete first pass, which reads every file again."""
    _, checkpoint = await to_sweep(src, None)
    state = checkpoint_policy.parse(checkpoint.value)
    assert state is not None
    again = Checkpoint(checkpoint_policy.format_state(replace(state, since=None, incomplete=True)))
    return lambda: _changes(src, again)


async def _outcome(call: Callable[[], Awaitable[Any]]) -> Found:
    try:
        found: Found = await call()
    except ListingFailed:
        return "failed"  # the root itself is gone: nothing is deleted
    return found


def _at_the_start_of_the_group(monkeypatch: pytest.MonkeyPatch, actions: list[Any]) -> None:
    """No group: ``actions`` run where the first one would begin."""
    without_cache(monkeypatch)

    async def begin_group(_backend: SmbBackend) -> None:
        while actions:
            actions.pop(0)()

    monkeypatch.setattr(SmbBackend, "begin_group", begin_group)


@pytest.mark.parametrize("at", TREE)
@pytest.mark.parametrize(("kind", "undone"), RACES)
@pytest.mark.parametrize(
    "method", [_discover, _walk, _bare_walk, _sweep], ids=["discover", "walk", "bare", "sweep"]
)
async def test_a_directory_exchanged_during_the_reads(
    area: Area,
    groups: Groups,
    monkeypatch: pytest.MonkeyPatch,
    method: Callable[[Source], Awaitable[Callable[[], Awaitable[Any]]]],
    kind: str,
    undone: bool,
    at: str,
) -> None:
    # The sweep takes the files in the order of their ids; one is read before the exchange.
    names = ["a", "b"]
    if method is _sweep:
        names.sort(key=lambda name: support.file_id(area.root / "in/d/g" / name))
    exchange = Exchange(area, kind, at, names[1])
    groups.wires.rewrites.append(exchange.follow)
    groups.wires.afters.append(exchange.name)
    call = await method(smb_support.smb_source(area.stand, f"{area.name}/in"))
    groups.confirmed.clear()
    done: list[bool] = []

    def once() -> None:
        done.append(True)
        exchange.do()

    groups.when(f"\\g\\{names[1]}", READ, once)
    if undone:
        groups.before_confirm.append(exchange.undo)
    found = await _outcome(call)
    assert done == [True]
    confirmed = list(groups.confirmed)
    assert OUTSIDE_REVISION not in repr(found)
    if not undone:
        exchange.undo()

    call = await method(smb_support.smb_source(area.stand, f"{area.name}/in"))
    actions = [exchange.do, exchange.undo] if undone else [exchange.do]
    with monkeypatch.context() as patch:
        _at_the_start_of_the_group(patch, actions)
        assert found == await _outcome(call)
    assert actions == []
    assert confirmed == [False]
