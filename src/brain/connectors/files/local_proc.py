"""The ``/proc`` reads of the local ``access`` (blocking; ``docs/work/M04-7.md`` decision 10).

These are the only files ``access`` opens by absolute path besides the M04-6 calls, each with
``os.open(path, O_RDONLY | O_NOFOLLOW | O_NOCTTY | O_CLOEXEC)``, a bounded ``os.read`` loop of at
most bound + 1 bytes (more than the bound gives ``None``) and ``os.close`` in ``finally``:

- once per call: ``/proc/self/uid_map`` and ``/proc/self/gid_map`` (4096 bytes each),
  ``/proc/sys/fs/overflowuid`` and ``/proc/sys/fs/overflowgid`` (64 bytes each, a decimal number
  with one trailing newline), and ``/proc/self/mountinfo`` (1 MiB), read last;
- once per node: ``/proc/self/fdinfo/<n>`` (4096 bytes) of the node's own descriptor, still open.

Any error opening or reading one gives ``None`` for that value, never an exception. No ``ctypes``,
``fcntl`` or ``statfs`` call is made.
"""

from __future__ import annotations

import os

from brain.connectors.files import mount_calc

FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NOCTTY | os.O_CLOEXEC
UID_MAP = "/proc/self/uid_map"
GID_MAP = "/proc/self/gid_map"
MOUNTINFO = "/proc/self/mountinfo"
OVERFLOW_UID = "/proc/sys/fs/overflowuid"
OVERFLOW_GID = "/proc/sys/fs/overflowgid"
FDINFO = "/proc/self/fdinfo/"
MAP_BYTES = 4096
MOUNTINFO_BYTES = 1024 * 1024
OVERFLOW_BYTES = 64
FDINFO_BYTES = 4096


def _read_all(fd: int, bound: int) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    while total <= bound:
        chunk = os.read(fd, bound + 1 - total)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return None if total > bound else b"".join(chunks)


def read_text(path: str, bound: int) -> str | None:
    """The text of ``path``, at most ``bound`` bytes, or ``None`` on any error or a longer one."""
    try:
        fd = os.open(path, FLAGS)
    except OSError:
        return None
    data: bytes | None = None
    try:
        data = _read_all(fd, bound)
    except OSError:
        data = None
    finally:
        try:
            os.close(fd)
        except OSError:
            data = None
    return None if data is None else data.decode("utf-8", "surrogateescape")


def uid_map() -> str | None:
    return read_text(UID_MAP, MAP_BYTES)


def gid_map() -> str | None:
    return read_text(GID_MAP, MAP_BYTES)


def overflow_uid() -> int | None:
    return mount_calc.decimal_line(read_text(OVERFLOW_UID, OVERFLOW_BYTES))


def overflow_gid() -> int | None:
    return mount_calc.decimal_line(read_text(OVERFLOW_GID, OVERFLOW_BYTES))


def mountinfo() -> str | None:
    return read_text(MOUNTINFO, MOUNTINFO_BYTES)


def mount_id(fd: int) -> int | None:
    """The mount id of the open descriptor ``fd`` (the single ``mnt_id:`` line of its fdinfo)."""
    if type(fd) is not int or fd < 0:
        return None
    return mount_calc.fdinfo_mount_id(read_text(f"{FDINFO}{fd}", FDINFO_BYTES))
