"""Test-side helpers for ``docs/work/M04-7.md``: an encoder of ``system.posix_acl_access`` values
(no ``setfacl`` binary, no dependency), builders of ``NodeAccess``/``ItemAccess`` facts, and
synthetic ``/proc`` texts. Every id is a synthetic number; every host is under ``.test``.
"""

from __future__ import annotations

import os
import struct
from collections.abc import Iterable, Sequence
from pathlib import Path

from brain.connectors.files.backend import ItemAccess, NodeAccess

ATTRIBUTE = "system.posix_acl_access"
USER_OBJ, USER, GROUP_OBJ, GROUP, MASK, OTHER = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
UNDEFINED = 4294967295
HOST = "share.test"
IDENTITY = "         0          0 4294967295\n"
MOUNT_ID = 41
ROOT_MOUNT_ID = 40


def encode(entries: Iterable[tuple[int, int, int]], version: int = 2) -> bytes:
    """``(tag, perm, id)`` entries as the kernel's little-endian ``posix_acl_xattr`` value."""
    value = struct.pack("<I", version)
    for tag, perm, ident in entries:
        value += struct.pack("<HHI", tag, perm, ident)
    return value


def acl(
    owner: int,
    group: int,
    other: int,
    *,
    mask: int | None = None,
    users: Sequence[tuple[int, int]] = (),
    groups: Sequence[tuple[int, int]] = (),
) -> bytes:
    """An ACL value in the kernel's canonical order (named entries sorted by id)."""
    entries = [(USER_OBJ, owner, UNDEFINED)]
    entries += [(USER, perm, ident) for ident, perm in sorted(users)]
    entries.append((GROUP_OBJ, group, UNDEFINED))
    entries += [(GROUP, perm, ident) for ident, perm in sorted(groups)]
    if mask is not None:
        entries.append((MASK, mask, UNDEFINED))
    entries.append((OTHER, other, UNDEFINED))
    return encode(entries)


def mode_of(owner: int, group: int, other: int, mask: int | None = None) -> int:
    """The mode bits the kernel sets for an ACL with these entries."""
    return owner << 6 | (group if mask is None else mask) << 3 | other


def set_acl(path: Path | str, value: bytes) -> None:
    os.setxattr(path, ATTRIBUTE, value, follow_symlinks=False)


def mountinfo_line(mount_id: int, fstype: str = "ext4", options: str = "rw,relatime") -> str:
    return f"{mount_id} 1 8:1 / /m{mount_id} {options} shared:1 - {fstype} /dev/synthetic rw\n"


def mountinfo(*lines: str) -> str:
    return "".join(lines) or mountinfo_line(ROOT_MOUNT_ID) + mountinfo_line(MOUNT_ID)


def node(
    kind: str = "directory",
    uid: int = 1000,
    gid: int = 100,
    mode: int = 0o755,
    *,
    acl_value: bytes | None = None,
    other_mechanism: bool = False,
    mount_id: int | None = MOUNT_ID,
) -> NodeAccess:
    return NodeAccess(
        kind="file" if kind == "file" else "directory",
        uid=uid,
        gid=gid,
        mode=mode,
        ctime_ns=1,
        acl=acl_value,
        other_mechanism=other_mechanism,
        mount_id=mount_id,
    )


def top(mode: int = 0o755) -> NodeAccess:
    """``/``: owned by 0:0, on its own mount."""
    return node("directory", 0, 0, mode, mount_id=ROOT_MOUNT_ID)


def item(
    nodes: Sequence[NodeAccess],
    *,
    uid_map: str | None = IDENTITY,
    gid_map: str | None = IDENTITY,
    info: str | None = None,
    overflow_uid: int | None = 65534,
    overflow_gid: int | None = 65534,
) -> ItemAccess:
    return ItemAccess(
        uid_map=uid_map,
        gid_map=gid_map,
        mountinfo=mountinfo() if info is None else info,
        overflow_uid=overflow_uid,
        overflow_gid=overflow_gid,
        nodes=tuple(nodes),
    )


def acl_supported(directory: Path) -> bool:
    """Whether ``directory``'s filesystem stores a POSIX access ACL with a named entry."""
    probe = directory / ".acl-probe"
    probe.write_bytes(b"")
    try:
        set_acl(probe, acl(6, 4, 0, mask=4, groups=[(5001, 4)]))
        return os.getxattr(probe, ATTRIBUTE) != b""
    except OSError:
        return False
    finally:
        probe.unlink()
