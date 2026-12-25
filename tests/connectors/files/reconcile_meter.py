"""Where a reconcile over SMB spends its time (``docs/work/M12-52.md`` decision 1).

:class:`Meter` times named parts of one run (wall time and CPU time of this process, all its
threads; a part's own time, without the parts inside it) and counts the answers received from the
SMB server in each. :func:`install` puts it around the calls below; nothing of the backend's
behaviour changes. A reconcile does one thing at a time, so one stack of parts is enough.

- ``connect and negotiate``: ``Connection.connect`` (TCP and ``NEGOTIATE``);
- ``login``: ``Session.connect`` and the check of its final answer;
- ``tree connect``: the rest of ``smb_transport._establish``;
- ``directories`` and ``file``: each request on a handle, by how the handle was opened;
- ``close``: ``Wire.release`` (tree disconnect, logoff, socket and receive thread);
- ``database``: the pool and every exchange with PostgreSQL;
- what is left of the whole is this process's own computing (:data:`REST`).

The answers are also counted by the contract call, the backend step (``list_directory``,
``read_file``, ``access``; else the opening and release of the connection) and the part.

``delay_s`` is slept after each answer, inside the part that asked for it. Counts and times only.
"""

from __future__ import annotations

import contextlib
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool
from smbprotocol.connection import Connection
from smbprotocol.session import Session

from brain.connectors.files import FileShareConnector, smb_ops, smb_transport, smb_wire

NEGOTIATE, LOGIN, TREE = "connect and negotiate", "login", "tree connect"
DIRECTORIES, FILE, CLOSE = "directories", "file", "close"
DATABASE, REST = "database", "own computing"
CONNECTION, OPERATIONS = "connection", ("list_directory", "read_file", "access")
PARTS = (NEGOTIATE, LOGIN, TREE, DIRECTORIES, FILE, CLOSE, DATABASE, REST)
DISCOVER, PERMISSIONS, ENGINE = "discover", "permissions calls", "engine"


class Meter:
    def __init__(self) -> None:
        self.delay_s = 0.0
        self.reset()

    def reset(self) -> None:
        self.wall: defaultdict[str, float] = defaultdict(float)
        self.cpu: defaultdict[str, float] = defaultdict(float)
        self.requests: Counter[str] = Counter()
        self.phase_wall: defaultdict[str, float] = defaultdict(float)
        self.phase = ENGINE
        self.operation = CONNECTION  # the backend step that runs; else opening and releasing
        self.calls: Counter[str] = Counter()  # of each step
        self.asked: Counter[tuple[str, str, str]] = Counter()  # (phase, step, part)
        self.slept = 0.0
        self._stack: list[list[Any]] = []  # [part, wall of the parts inside, their CPU]

    @contextlib.contextmanager
    def part(self, name: str) -> Iterator[None]:
        frame: list[Any] = [name, 0.0, 0.0]
        self._stack.append(frame)
        wall, cpu = time.perf_counter(), time.process_time()
        try:
            yield
        finally:
            wall, cpu = time.perf_counter() - wall, time.process_time() - cpu
            self._stack.pop()
            self.wall[name] += wall - frame[1]
            self.cpu[name] += cpu - frame[2]
            if self._stack:
                self._stack[-1][1] += wall
                self._stack[-1][2] += cpu

    def answered(self) -> None:
        part = self._stack[-1][0] if self._stack else REST
        self.requests[part] += 1
        self.asked[self.phase, self.operation, part] += 1
        if self.delay_s:
            started = time.perf_counter()
            time.sleep(self.delay_s)
            self.slept += time.perf_counter() - started


def _timed(meter: Meter, name: str, call: Callable[..., Any]) -> Callable[..., Any]:
    def timed(*args: Any, **kwargs: Any) -> Any:
        with meter.part(name):
            return call(*args, **kwargs)

    return timed


def _awaited(meter: Meter, call: Callable[..., Any]) -> Callable[..., Any]:
    async def awaited(*args: Any, **kwargs: Any) -> Any:
        with meter.part(DATABASE):
            return await call(*args, **kwargs)

    return awaited


def _phased(meter: Meter, phase: str, call: Callable[..., Any]) -> Callable[..., Any]:
    async def phased(*args: Any, **kwargs: Any) -> Any:
        before, meter.phase = meter.phase, phase
        started = time.perf_counter()
        try:
            return await call(*args, **kwargs)
        finally:
            meter.phase_wall[phase] += time.perf_counter() - started
            meter.phase = before

    return phased


def _stepped(meter: Meter, name: str, call: Callable[..., Any]) -> Callable[..., Any]:
    def stepped(*args: Any, **kwargs: Any) -> Any:
        before, meter.operation = meter.operation, name
        meter.calls[name] += 1
        try:
            return call(*args, **kwargs)
        finally:
            meter.operation = before

    return stepped


def _wire(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    kinds: dict[bytes, str] = {}
    wire = smb_transport.Wire
    create = wire.create

    def created(self: Any, path: str, access: int, options: int) -> Any:
        kind = DIRECTORIES if options & smb_wire.FILE_DIRECTORY_FILE else FILE
        with meter.part(kind):
            found = create(self, path, access, options)
        kinds[found.file_id] = kind
        return found

    def on_handle(call: Callable[..., Any]) -> Callable[..., Any]:
        def timed(self: Any, file_id: bytes, *args: Any, **kwargs: Any) -> Any:
            with meter.part(kinds[file_id]):
                return call(self, file_id, *args, **kwargs)

        return timed

    monkeypatch.setattr(wire, "create", created)
    for name in ("query_info", "query_directory", "read", "close"):
        monkeypatch.setattr(wire, name, on_handle(getattr(wire, name)))
    monkeypatch.setattr(wire, "release", _timed(meter, CLOSE, wire.release))


def install(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    _wire(meter, monkeypatch)
    for owner, name, part in (
        (Connection, "connect", NEGOTIATE),
        (Session, "connect", LOGIN),
        (smb_transport, "check_final_setup", LOGIN),
        (smb_transport, "_establish", TREE),
    ):
        monkeypatch.setattr(owner, name, _timed(meter, part, getattr(owner, name)))
    receive = smb_transport.GuardedConnection.receive

    def received(self: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return receive(self, *args, **kwargs)
        finally:
            meter.answered()

    monkeypatch.setattr(smb_transport.GuardedConnection, "receive", received)
    for owner, name in (
        (psycopg.AsyncConnection, "wait"),
        (psycopg.AsyncCursor, "execute"),
        (psycopg.AsyncCursor, "executemany"),
        (AsyncConnectionPool, "getconn"),
        (AsyncConnectionPool, "putconn"),
    ):
        monkeypatch.setattr(owner, name, _awaited(meter, getattr(owner, name)))
    for name in OPERATIONS:
        monkeypatch.setattr(smb_ops, name, _stepped(meter, name, getattr(smb_ops, name)))
    for name, phase in (
        ("discover", DISCOVER),
        ("permissions", PERMISSIONS),
        ("permissions_of", PERMISSIONS),
    ):
        call = getattr(FileShareConnector, name)
        monkeypatch.setattr(FileShareConnector, name, _phased(meter, phase, call))
