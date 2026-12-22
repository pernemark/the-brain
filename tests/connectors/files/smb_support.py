"""The SMB stand-in for the file-share tests (``docs/work/M04-20.md`` criteria 4, 5, 9 and 10).

The stand-in is the Samba service of ``scripts/dev/test-services.sh``, given by the
``BRAIN_TEST_SMB_*`` variables (``brain.testing.services``; without them a test skips locally and
fails in CI). ``BRAIN_TEST_SMB_SHARE_DIR`` is the host path of the share's root, read by name.

Each test gets its own directory in the share (:class:`Area`): the source's ``share_path`` names
it, and a sibling directory beside it holds the outside canary, so a name that escaped the root
would still reach something the server can open. Everything here is synthetic; the password is
the stand-in's test password, read from its file and never printed.

:class:`CountingWire` wraps the backend's wire (``smb_paths.Paths``) so a test can count the
requests the backend makes and put a seam between the backend and the transport.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import stat
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import smb_paths
from brain.core.connector_api import SecretReader, Source, SourceLimits
from brain.testing import services
from brain.testing.fake_fetch import replay_fetcher
from tests.connectors.files import support

SHARE_DIR = "BRAIN_TEST_SMB_SHARE_DIR"
USER_REF = "smb-user"
PASSWORD_REF = "smb-password"
PRINCIPAL_HOST = "share.test"
EVERYONE = "S-1-1-0"
REQUESTS = ("create", "query_info", "query_directory", "read", "close")


@dataclass(frozen=True)
class StandIn:
    host: str
    port: int
    share: str
    user: str
    password: str
    share_dir: Path


def stand_in() -> StandIn:
    share_dir = Path(services.require(SHARE_DIR))
    if share_dir.is_symlink() or not share_dir.is_dir():
        pytest.fail(f"{SHARE_DIR} is not a directory", pytrace=False)
    return StandIn(
        host=services.smb_host(),
        port=int(services.require(services.SMB_PORT)),
        share=services.require(services.SMB_SHARE),
        user=services.require(services.SMB_USER),
        password=services.smb_password(),
        share_dir=share_dir,
    )


@dataclass
class Area:
    """One test's directory in the share (``root``) and the outside sibling with the canary."""

    stand: StandIn
    name: str
    outside_name: str

    @property
    def root(self) -> Path:
        return self.stand.share_dir / self.name

    @property
    def outside(self) -> Path:
        return self.stand.share_dir / self.outside_name


def make_area(stand: StandIn) -> Area:
    """A fresh directory (mode 0777, so files the server creates there are the account's) and an
    outside sibling holding :data:`support.OUTSIDE_NAME` with :data:`support.OUTSIDE_CANARY`."""
    tag = uuid.uuid4().hex[:12]
    area = Area(stand, f"t-{tag}", f"o-{tag}")
    for directory in (area.root, area.outside):
        directory.mkdir()
        directory.chmod(0o777)
    canary = area.outside / support.OUTSIDE_NAME
    canary.write_bytes(support.OUTSIDE_CANARY)
    canary.chmod(0o666)
    (area.outside / "secret").write_bytes(support.OUTSIDE_CANARY)
    return area


def remove_area(area: Area) -> None:
    for directory in (area.root, area.outside):
        for path, dirs, _ in os.walk(directory):
            for name in dirs:
                child = Path(path) / name
                if not child.is_symlink():
                    with contextlib.suppress(OSError):
                        child.chmod(0o777)
        shutil.rmtree(directory, ignore_errors=True)


def area_fixture() -> Iterator[Area]:
    area = make_area(stand_in())
    try:
        yield area
    finally:
        remove_area(area)


def smb_source(
    stand: StandIn,
    share_path: str | None,
    *,
    user: str | None = None,
    password: str | None = None,
    share: str | None = None,
    port: int | None = None,
    allow: bool = True,
    share_access: list[str] | None = None,
    limit: int | None = None,
    **extra: object,
) -> Source:
    """A source of the stand-in's share under ``share_path``, whose fetcher allows exactly the
    stand-in's literal and port for this source (``replay_fetcher(allow=[...])``)."""
    source_id = uuid.uuid4()
    entry = {
        "sources": [str(source_id)],
        "host": stand.host,
        "ports": [stand.port if port is None else port],
        "networks": ["127.0.0.0/8"],
    }
    fetcher = replay_fetcher([], source_id=source_id, allow=[entry] if allow else [])
    config: dict[str, object] = {
        "backend": "smb",
        "base_url": support.BASE_URL,
        "host": stand.host,
        "port": stand.port if port is None else port,
        "share": stand.share if share is None else share,
        "username_ref": USER_REF,
        "password_ref": PASSWORD_REF,
        "principal_host": PRINCIPAL_HOST,
        "share_access": [EVERYONE] if share_access is None else share_access,
    }
    if share_path is not None:
        config["share_path"] = share_path
    config.update(extra)
    values = {
        USER_REF: stand.user if user is None else user,
        PASSWORD_REF: stand.password if password is None else password,
    }
    return Source(
        source_id,
        "files",
        config,
        SecretReader(lambda name: values[name]),
        SourceLimits() if limit is None else SourceLimits(max_item_bytes=limit),
        fetcher=fetcher,
        known=support.new_view(source_id),
    )


def handles() -> int:
    """Descriptors (sockets included) plus threads other than the event loop's worker pool."""
    threads = [t for t in threading.enumerate() if not t.name.startswith("asyncio_")]
    return support.open_fds() + 1000 * len(threads)


class Connects:
    """Every ``(address, port)`` a connect was tried to (``tried``), those that a socket was
    opened to (``calls``) and the sockets; ``before`` runs before each connect."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[str, int]] = []
        self.tried: list[tuple[str, int]] = []
        self.sockets: list[socket.socket] = []
        self.before: Callable[[], None] | None = None
        self.original = socket.create_connection

        def create_connection(address: tuple[str, int], *args: Any, **kwargs: Any) -> Any:
            self.tried.append((str(address[0]), int(address[1])))
            if self.before is not None:
                self.before()
            opened = self.original(address, *args, **kwargs)
            self.calls.append((str(address[0]), int(address[1])))
            self.sockets.append(opened)
            return opened

        monkeypatch.setattr(socket, "create_connection", create_connection)

    def held(self) -> list[str]:
        """What a finished call still holds, read at once: an open socket or a live thread of the
        library."""
        sockets = [str(s) for s in self.sockets if s.fileno() != -1]
        return sockets + [t.name for t in threading.enumerate() if t.name.startswith("msg_worker")]


Hook = Callable[[str, tuple[Any, ...]], None]
Rewrite = Callable[[str, tuple[Any, ...]], tuple[Any, ...]]
After = Callable[[str, tuple[Any, ...], Any], Any]


@dataclass
class Wires:
    """Every wire the backend opened in this test, and the seams applied to each request: a
    ``hook`` sees it before it is sent, a ``rewrite`` may change its arguments, an ``after`` may
    change its result (the backend sees what the seam returns, as from the server)."""

    opened: list[CountingWire] = field(default_factory=list)
    hooks: list[Hook] = field(default_factory=list)
    rewrites: list[Rewrite] = field(default_factory=list)
    afters: list[After] = field(default_factory=list)

    def total(self) -> int:
        return sum(wire.total() for wire in self.opened)

    def log(self) -> list[tuple[str, tuple[Any, ...]]]:
        return [entry for wire in self.opened for entry in wire.log]


@dataclass
class CountingWire:
    """The backend's wire, counting each request and applying the seams of ``wires``."""

    inner: Any
    wires: Wires
    counts: dict[str, int] = field(default_factory=dict)
    log: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)

    def __getattr__(self, name: str) -> Any:
        value = getattr(self.inner, name)
        if name not in REQUESTS:
            return value

        def counted(*args: Any) -> Any:
            for hook in list(self.wires.hooks):
                hook(name, args)
            for rewrite in list(self.wires.rewrites):
                args = rewrite(name, args)
            self.counts[name] = self.counts.get(name, 0) + 1
            self.log.append((name, args))
            result = value(*args)
            for after in list(self.wires.afters):
                result = after(name, args, result)
            return result

        return counted

    def total(self) -> int:
        return sum(self.counts.values())


def count_wires(monkeypatch: pytest.MonkeyPatch) -> Wires:
    wires = Wires()
    original = smb_paths.Paths.__init__

    def init(self: smb_paths.Paths, wire: Any, root: smb_paths.Root) -> None:
        counting = CountingWire(wire, wires)
        wires.opened.append(counting)
        original(self, counting, root)

    monkeypatch.setattr(smb_paths.Paths, "__init__", init)
    return wires


class HostWriter:
    """Builds a fixture tree host-side in the share directory (``ShareWriter``)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _at(self, path: str) -> Path:
        return self.root / path

    def file(self, path: str, data: bytes) -> None:
        self._at(path).write_bytes(data)
        self._at(path).chmod(0o666)

    def directory(self, path: str) -> None:
        self._at(path).mkdir()
        self._at(path).chmod(0o777)

    def symlink(self, path: str, target: str) -> None:
        os.symlink(target, self._at(path))

    def fifo(self, path: str) -> None:
        os.mkfifo(self._at(path))

    def hard_link(self, path: str, existing: str) -> None:
        os.link(self._at(existing), self._at(path))

    def rename(self, old: str, new: str) -> None:
        os.rename(self._at(old), self._at(new))

    def chmod(self, path: str, mode: int) -> None:
        os.chmod(self._at(path), mode)

    def set_acl(self, path: str, value: bytes) -> None:
        raise AssertionError("the SMB share has no POSIX ACL fixture")

    def chown(self, path: str, uid: int, gid: int) -> None:
        raise AssertionError("the SMB share has no owner fixture")


def inode(path: Path) -> int:
    return os.lstat(path).st_ino


def is_directory(path: Path) -> bool:
    return stat.S_ISDIR(os.lstat(path).st_mode)
