"""A test-side encoder of NT security descriptors (MS-DTYP 2.4.2, 2.4.4, 2.4.5, 2.4.6).

Independent of ``sd_calc``: the parser's tests decode what this encodes, and the SMB fixtures send
what this encodes to the stand-in. Every SID used with it is synthetic or well known.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass

ALLOW = 0x00
DENY = 0x01
SELF_RELATIVE = 0x8000
DACL_PRESENT = 0x0004
# A synthetic machine SID (scripts/dev/samba/entrypoint.sh sets the same one on the stand-in).
MACHINE = "S-1-5-21-1111111111-2222222222-3333333333"
EVERYONE = "S-1-1-0"
NETWORK = "S-1-5-2"
AUTHENTICATED = "S-1-5-11"
SYSTEM = "S-1-5-18"


@dataclass(frozen=True)
class Ace:
    type: int
    flags: int
    mask: int
    sid: str


def allow(sid: str, mask: int, flags: int = 0) -> Ace:
    return Ace(ALLOW, flags, mask, sid)


def deny(sid: str, mask: int, flags: int = 0) -> Ace:
    return Ace(DENY, flags, mask, sid)


def sid(text: str) -> bytes:
    """The binary form of a SID in ``S-1-<authority>-<sub>...`` text."""
    parts = text.split("-")
    assert parts[:2] == ["S", "1"], text
    authority = int(parts[2])
    subs = [int(p) for p in parts[3:]]
    return (
        bytes([1, len(subs)]) + authority.to_bytes(6, "big") + struct.pack(f"<{len(subs)}I", *subs)
    )


def ace(entry: Ace) -> bytes:
    body = struct.pack("<I", entry.mask) + sid(entry.sid)
    return struct.pack("<BBH", entry.type, entry.flags, 4 + len(body)) + body


def acl(entries: Sequence[Ace], revision: int = 2) -> bytes:
    body = b"".join(ace(e) for e in entries)
    return struct.pack("<BBHHH", revision, 0, 8 + len(body), len(entries), 0) + body


def descriptor(
    owner: str | None,
    group: str | None,
    dacl: Sequence[Ace] | None,
    *,
    control: int = SELF_RELATIVE | DACL_PRESENT,
    revision: int = 2,
) -> bytes:
    """A self-relative descriptor: header, then the DACL, the owner and the group, in that order.
    ``dacl`` ``None`` leaves the DACL offset 0 (a NULL DACL when ``DACL_PRESENT`` is set)."""
    parts: list[bytes] = []
    offset = 20
    offsets = []
    for chunk in (
        None if dacl is None else acl(dacl, revision),
        None if owner is None else sid(owner),
        None if group is None else sid(group),
    ):
        if chunk is None:
            offsets.append(0)
            continue
        offsets.append(offset)
        parts.append(chunk)
        offset += len(chunk)
    dacl_at, owner_at, group_at = offsets
    header = struct.pack("<BBHIIII", 1, 0, control, owner_at, group_at, 0, dacl_at)
    return header + b"".join(parts)


def revision_of(data: bytes) -> int:
    """The revision byte of the DACL of ``data``."""
    return data[_dacl_at(data)]


def with_revision(data: bytes, revision: int) -> bytes:
    """``data`` with that DACL revision and no other byte changed."""
    at = _dacl_at(data)
    return data[:at] + bytes([revision]) + data[at + 1 :]


def _dacl_at(data: bytes) -> int:
    (at,) = struct.unpack_from("<I", data, 16)
    assert 20 <= at < len(data), "no DACL"
    return int(at)


def user(rid: int) -> str:
    """A synthetic account SID of the stand-in's machine."""
    return f"{MACHINE}-{rid}"


def unix_user(uid: int) -> str:
    """Samba's SID for a unix user without an account (``S-1-22-1-<uid>``)."""
    return f"S-1-22-1-{uid}"


def unix_group(gid: int) -> str:
    """Samba's SID for a unix group without a mapping (``S-1-22-2-<gid>``)."""
    return f"S-1-22-2-{gid}"
