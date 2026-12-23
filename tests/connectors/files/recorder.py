"""A recorder of the local backend's file system calls (``docs/work/M04-6.md`` criterion 4).

It stands in for the ``os`` module of ``local_fs``, ``local_listing`` and ``local_read`` and checks
every call as it is made. Allowed: ``open`` of ``/`` (``O_DIRECTORY | O_NOFOLLOW``), the first step
of opening the root one component at a time; ``dup`` of a descriptor; ``open`` of one raw component
relative to a directory descriptor with ``O_NOFOLLOW`` and either ``O_DIRECTORY`` or ``O_PATH``;
``open`` of ``/proc/self/fd/<n>`` for an ``O_PATH`` descriptor the backend opened and
``fstat``-checked; ``stat`` of one component relative to a descriptor without following links;
``scandir`` of a descriptor; ``read`` of a descriptor opened through ``/proc/self/fd``. Anything
else (``lstat``, ``readlink``, ``listdir`` or ``scandir`` of a path, a joined or absolute path) is
a violation.

For ``access`` (``docs/work/M04-7.md`` criterion 4) it also stands in for ``os`` in ``local_access``
and ``local_proc``. ``listxattr``/``getxattr`` are allowed only on ``/proc/self/fd/<n>`` of a
descriptor the backend got from ``os.open``, still holds and has ``fstat``-ed, with
``follow_symlinks=True`` (and only for ``system.posix_acl_access``). Between :meth:`begin_access`
and :meth:`end_access` (the conftest wraps ``local_access.access``), and never outside, the
``/proc`` files of decision 10 are allowed: each of :data:`PROC_FILES` once per call, and
``/proc/self/fdinfo/<n>`` once per ``<n>`` for a descriptor the backend got from ``os.open`` and has
not closed; only with exactly :data:`PROC_FLAGS`, read for at most bound + 1 bytes in all (each
size asked for plus the bytes already returned), and closed before the call ends. Every ``/proc``
open is recorded in :attr:`events` with the descriptors open at that moment.

When a root is opened (``docs/work/M04-10.md`` decision 3), between :meth:`begin_mount_check` and
:meth:`end_mount_check` (the conftest wraps ``local_volume.same_mount``), only
``/proc/self/fdinfo/<n>`` is allowed, under the same rules: once per ``<n>`` for a descriptor the
backend holds from ``os.open``, with :data:`PROC_FLAGS`, bounded and closed before the check ends;
each is recorded in :attr:`events` as ``("mount", path, open fds)``.

The containment check (``docs/work/M04-21.md``) reads the same ``fdinfo`` in any call, under the
same rules: of a descriptor the backend holds from ``os.open``, or of its own ``dup`` of the
root's, once per descriptor while it is open. Outside an ``access`` call, and for a duplicate
inside one, it is recorded as ``("volume", path, open fds)``. Inside an ``access`` call it is that
node's one read.
"""

from __future__ import annotations

import os
import threading
from types import ModuleType
from typing import Any

PROC = "/proc/self/fd/"
FDINFO = "/proc/self/fdinfo/"
FDINFO_BYTES = 4096
PROC_FILES = {
    "/proc/self/uid_map": 4096,
    "/proc/self/gid_map": 4096,
    "/proc/self/mountinfo": 1024 * 1024,
    "/proc/sys/fs/overflowuid": 64,
    "/proc/sys/fs/overflowgid": 64,
}
PROC_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NOCTTY | os.O_CLOEXEC
ACL = "system.posix_acl_access"


def _one_component(name: object) -> bool:
    return (
        type(name) is bytes
        and name not in (b"", b".", b"..")
        and b"/" not in name
        and b"\x00" not in name
    )


class OsRecorder:
    def __init__(self, real: ModuleType, root: str) -> None:
        self._real = real
        self.root = root
        self.lock = threading.Lock()
        self.violations: list[str] = []
        self.calls: list[tuple[str, object]] = []
        self.path_fds: dict[int, bytes] = {}  # O_PATH descriptor -> the name it opened
        self.checked: set[int] = set()
        self.read_fds: dict[int, bytes] = {}  # reading descriptor -> the name behind it
        self.reopened: list[bytes] = []  # every name opened for reading
        self.reads: list[bytes] = []  # the name behind every read call
        self.opened: set[int] = set()  # every descriptor from ``open`` not yet closed
        self.checked_any: set[int] = set()  # of those, the ``fstat``-ed ones
        self.duplicates: set[int] = set()  # descriptors from ``dup`` not yet closed
        self.volume_seen: set[int] = set()  # descriptors whose volume was checked, still open
        self.in_access = False
        self.in_mount_check = False
        self.proc_seen: set[str] = set()  # ``/proc`` paths opened in this ``access`` call
        self.proc_fds: dict[int, list[Any]] = {}  # descriptor -> [path, bound, bytes returned]
        self.events: list[tuple[str, str, frozenset[int]]] = []  # ("proc", path, open fds)
        self.attributes: list[tuple[str, int]] = []  # (call, descriptor) of attribute calls

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def _bad(self, what: str) -> None:
        with self.lock:
            self.violations.append(what)

    def open(self, path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        self.calls.append(("open", path))
        o_path = getattr(self._real, "O_PATH", 0)
        nofollow = bool(flags & os.O_NOFOLLOW)
        reading: bytes | None = None
        if dir_fd is None and path == "/":
            if not (nofollow and flags & os.O_DIRECTORY):
                self._bad("/ opened without O_NOFOLLOW | O_DIRECTORY")
        elif type(dir_fd) is int and _one_component(path):
            if not nofollow or not (flags & os.O_DIRECTORY or flags & o_path):
                self._bad("a component opened without O_NOFOLLOW and O_DIRECTORY or O_PATH")
        elif (
            dir_fd is None
            and type(path) is str
            and path.startswith(("/proc/self/", "/proc/sys/"))
            and not path.startswith(PROC)
        ):
            return self._open_proc(path, flags)
        elif dir_fd is None and type(path) is str and path.startswith(PROC):
            number = int(path[len(PROC) :])
            if number not in self.path_fds or number not in self.checked or flags & o_path:
                self._bad("a /proc/self/fd reopen of a descriptor the backend did not check")
            reading = self.path_fds.get(number, b"?")
        else:
            self._bad("an open of a joined, absolute or relative path")
        fd: int = self._real.open(path, flags, mode, dir_fd=dir_fd)
        with self.lock:
            self.opened.add(fd)
            if flags & o_path and type(path) is bytes:
                self.path_fds[fd] = path
            if reading is not None:
                self.read_fds[fd] = reading
                self.reopened.append(reading)
        return fd

    def dup(self, fd: int) -> int:
        copy: int = self._real.dup(fd)
        with self.lock:
            self.duplicates.add(copy)
        return copy

    def fstat(self, fd: int) -> os.stat_result:
        with self.lock:
            if fd in self.path_fds:
                self.checked.add(fd)
            if fd in self.opened:
                self.checked_any.add(fd)
        status: os.stat_result = self._real.fstat(fd)
        return status

    def stat(self, path: Any, *, dir_fd: int | None = None, follow_symlinks: bool = True) -> Any:
        self.calls.append(("stat", path))
        if type(dir_fd) is not int or not _one_component(path) or follow_symlinks:
            self._bad("a stat that is not one component in a descriptor, unfollowed")
        return self._real.stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    def scandir(self, path: Any) -> Any:
        self.calls.append(("scandir", path))
        if type(path) is not int:
            self._bad("a scandir of a path")
        return self._real.scandir(path)

    def read(self, fd: int, size: int) -> bytes:
        if fd in self.proc_fds:
            return self._read_proc(fd, size)
        with self.lock:
            name = self.read_fds.get(fd)
            self.reads.append(name or b"?")
        if name is None:
            self._bad("a read of a descriptor not reopened through /proc/self/fd")
        data: bytes = self._real.read(fd, size)
        return data

    def close(self, fd: int) -> None:
        with self.lock:
            self.opened.discard(fd)
            self.duplicates.discard(fd)
            self.volume_seen.discard(fd)
            self.checked_any.discard(fd)
            self.proc_fds.pop(fd, None)
            self.path_fds.pop(fd, None)
            self.checked.discard(fd)
            self.read_fds.pop(fd, None)
        self._real.close(fd)

    def lstat(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("lstat")
        return self._real.lstat(*args, **kwargs)

    def readlink(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("readlink")
        return self._real.readlink(*args, **kwargs)

    def listdir(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("listdir")
        return self._real.listdir(*args, **kwargs)

    def walk(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("walk")
        return self._real.walk(*args, **kwargs)

    # --- ``access``: attributes and ``/proc`` (``docs/work/M04-7.md`` criterion 4) ----------

    def begin_access(self) -> None:
        with self.lock:
            self.in_access = True
            self.proc_seen = set()

    def end_access(self) -> None:
        with self.lock:
            self.in_access = False
            still_open = list(self.proc_fds)
        if still_open:
            self._bad("a /proc file left open after the access call")

    def begin_mount_check(self) -> None:
        with self.lock:
            self.in_mount_check = True
            self.proc_seen = set()

    def end_mount_check(self) -> None:
        with self.lock:
            self.in_mount_check = False
            still_open = list(self.proc_fds)
        if still_open:
            self._bad("a /proc file left open after the mount check")

    def _attribute_target(self, call: str, path: Any, follow_symlinks: bool) -> None:
        number = -1
        if type(path) is str and path.startswith(PROC) and path[len(PROC) :].isdigit():
            number = int(path[len(PROC) :])
        with self.lock:
            held = number in self.opened and number in self.checked_any
            self.attributes.append((call, number))
        if not held:
            self._bad(f"{call} of something but /proc/self/fd of a checked descriptor")
        if not follow_symlinks:
            self._bad(f"{call} without following the /proc/self/fd magic link")

    def listxattr(self, path: Any, *, follow_symlinks: bool = True) -> list[str]:
        self.calls.append(("listxattr", path))
        self._attribute_target("listxattr", path, follow_symlinks)
        names: list[str] = self._real.listxattr(path, follow_symlinks=follow_symlinks)
        return names

    def getxattr(self, path: Any, attribute: Any, *, follow_symlinks: bool = True) -> bytes:
        self.calls.append(("getxattr", path))
        self._attribute_target("getxattr", path, follow_symlinks)
        if attribute != ACL:
            self._bad("getxattr of another attribute")
        value: bytes = self._real.getxattr(path, attribute, follow_symlinks=follow_symlinks)
        return value

    def setxattr(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("setxattr")
        return self._real.setxattr(*args, **kwargs)

    def removexattr(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("removexattr")
        return self._real.removexattr(*args, **kwargs)

    def _proc_bound(self, path: str) -> int | None:
        if path in PROC_FILES:
            return PROC_FILES[path]
        if path.startswith(FDINFO) and path[len(FDINFO) :].isdigit():
            number = int(path[len(FDINFO) :])
            held = number in self.opened or number in self.duplicates
            if held and number not in self.proc_fds:
                return FDINFO_BYTES
            self._bad("fdinfo of a descriptor the backend does not hold from open")
            return FDINFO_BYTES
        return None

    def _open_proc(self, path: str, flags: int) -> int:
        self.calls.append(("open", path))
        with self.lock:
            fdinfo_only = self.in_mount_check and not self.in_access
            number = int(path[len(FDINFO) :]) if path.startswith(FDINFO) else -1
            containment = number >= 0 and (
                number in self.duplicates or not (self.in_access or self.in_mount_check)
            )
            active = self.in_access or self.in_mount_check or containment
            if containment:
                repeated = number in self.volume_seen
                self.volume_seen.add(number)
            else:
                repeated = path in self.proc_seen
                self.proc_seen.add(path)
            phase = "volume" if containment else "mount" if fdinfo_only else "proc"
            self.events.append((phase, path, frozenset(self.opened)))
        bound = self._proc_bound(path)
        if not active:
            self._bad("a /proc open outside an access call")
        if fdinfo_only and not path.startswith(FDINFO):
            self._bad("a /proc file other than fdinfo in the mount check")
        if bound is None:
            self._bad("a /proc file outside the allow-list")
        if repeated:
            self._bad("a /proc file opened twice in one access call")
        if flags != PROC_FLAGS:
            self._bad("a /proc file opened with other flags")
        fd: int = self._real.open(path, flags)
        with self.lock:
            # An unlisted file is already a violation; its reads are not counted again.
            self.proc_fds[fd] = [path, 1 << 30 if bound is None else bound, 0]
        return fd

    def _read_proc(self, fd: int, size: int) -> bytes:
        with self.lock:
            entry = self.proc_fds[fd]
            over = entry[2] + size > entry[1] + 1  # bytes returned so far plus bytes asked
        if over:
            self._bad("a /proc read past its bound")
        data: bytes = self._real.read(fd, size)
        with self.lock:
            entry[2] += len(data)
        return data

    def write(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("write")
        return self._real.write(*args, **kwargs)
