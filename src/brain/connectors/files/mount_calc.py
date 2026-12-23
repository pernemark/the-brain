"""Parsers of the ``/proc`` texts the evidence depends on (pure; ``docs/work/M04-7.md`` decisions
8 to 10).

- :func:`identity_map`: a ``uid_map``/``gid_map`` that is exactly the identity map, one line whose
  three whitespace-separated fields are ``0``, ``0``, ``4294967295``.
- :func:`mounts`: ``/proc/self/mountinfo``. Per line, fields separated by single spaces (the
  kernel escapes spaces in paths; an empty field makes the whole text malformed): the mount id
  (first field, decimal), the per-mount options (sixth field) split on ``,`` into exact tokens, the
  optional fields up to a field that is exactly ``-``, then the filesystem type. A line without
  ``-``, with fewer than six fields before it, without a type or with a non-numeric id makes the
  whole text malformed (``None``).
- :func:`mount_of`: a node's mount, ``None`` (unknown) when its id is ``None``, matches no line,
  or matches two lines.
- :func:`fdinfo_mount_id`: the single ``mnt_id:`` line of ``/proc/self/fdinfo/<n>``.
- :func:`decimal_line`: ``/proc/sys/fs/overflowuid``/``overflowgid``, a decimal number with one
  trailing newline.
- :func:`one_mount`: whether a chain of directories lies on one volume and one mount
  (``docs/work/M04-10.md`` decision 3).
- :func:`same_mount`: whether one descriptor lies on the root's mount (``docs/work/M04-21.md``).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

# Decision 8: the only filesystem types whose modes and ACLs are what the kernel enforces here.
TRUSTED_TYPES = frozenset({"ext2", "ext3", "ext4", "xfs", "btrfs", "tmpfs"})
IDMAPPED = "idmapped"
IDENTITY_FIELDS = ["0", "0", "4294967295"]
MAX_ID = 4294967295
SEPARATOR = "-"
MANDATORY_FIELDS = 6
MNT_ID = "mnt_id:"
_DECIMAL = re.compile(r"0|[1-9][0-9]*", re.ASCII)


@dataclass(frozen=True)
class Mount:
    mount_id: int
    options: frozenset[str]
    fstype: str

    @property
    def idmapped(self) -> bool:
        return IDMAPPED in self.options

    @property
    def trusted(self) -> bool:
        return self.fstype in TRUSTED_TYPES


def _number(text: str) -> int | None:
    if not _DECIMAL.fullmatch(text):
        return None
    value = int(text)
    return value if value <= MAX_ID else None


def _lines(text: str) -> list[str] | None:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the final newline
    return None if any(line == "" for line in lines) else lines


def identity_map(text: str | None) -> bool:
    if text is None:
        return False
    lines = _lines(text)
    return lines is not None and len(lines) == 1 and lines[0].split() == IDENTITY_FIELDS


def _mount(line: str) -> Mount | None:
    fields = line.split(" ")
    if any(field == "" for field in fields):
        return None
    try:
        separator = fields.index(SEPARATOR, MANDATORY_FIELDS)
    except ValueError:
        return None
    if separator + 1 >= len(fields):
        return None
    mount_id = _number(fields[0])
    if mount_id is None:
        return None
    return Mount(mount_id, frozenset(fields[5].split(",")), fields[separator + 1])


def mounts(text: str | None) -> tuple[Mount, ...] | None:
    """Every line of ``mountinfo``, or ``None`` when it is missing or any line is malformed."""
    if text is None:
        return None
    lines = _lines(text)
    if lines is None:
        return None
    parsed = tuple(_mount(line) for line in lines)
    if any(mount is None for mount in parsed):
        return None
    return tuple(mount for mount in parsed if mount is not None)


def mount_of(table: tuple[Mount, ...] | None, mount_id: int | None) -> Mount | None:
    if table is None or mount_id is None:
        return None
    found = [mount for mount in table if mount.mount_id == mount_id]
    return found[0] if len(found) == 1 else None


def fdinfo_mount_id(text: str | None) -> int | None:
    if text is None:
        return None
    found = [line for line in text.split("\n") if line.startswith(MNT_ID)]
    if len(found) != 1:
        return None
    return _number(found[0][len(MNT_ID) :].strip(" \t"))


def decimal_line(text: str | None) -> int | None:
    if text is None or not text.endswith("\n"):
        return None
    return _number(text[:-1])


def same_mount(expected: int | None, found: int | None) -> bool:
    """True when both mount ids are known and equal; an unknown one never matches."""
    return expected is not None and found is not None and expected == found


def one_mount(chain: Sequence[tuple[int, int | None]]) -> bool:
    """True when ``chain`` (``(st_dev, mount id)`` of each directory, the covering allowed root
    first) is not empty, every mount id is known, and every pair equals the first: the same
    volume and the same mount, so neither a mount nor a bind mount of the same filesystem lies
    between the covering root and the configured root."""
    if not chain:
        return False
    first = chain[0]
    return first[1] is not None and all(pair == first for pair in chain)
