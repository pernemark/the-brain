"""NT security descriptors, parsed (pure; ``docs/work/M04-20.md`` decision 10; D5, D11).

:func:`parse` takes the bytes an SMB server returned for ``OWNER | GROUP | DACL`` and gives the
owner SID, the group SID and the DACL's entries, or ``None``, which means unknown. It accepts
MS-DTYP's self-relative ``SECURITY_DESCRIPTOR`` (2.4.6): revision 1, ``SE_SELF_RELATIVE``
set, every offset that is not 0 inside the buffer and 4-byte aligned, owner and group SIDs present,
``SE_DACL_PRESENT`` set with a DACL offset other than 0 (a NULL DACL grants everyone everything,
so it is unknown, never empty). The DACL (2.4.5) has revision 2, 3 or 4, an ``AclSize`` inside the
buffer and at most :data:`MAX_ACES` entries; each entry is ``ACCESS_ALLOWED_ACE`` (0x00) or
``ACCESS_DENIED_ACE`` (0x01) with flags among :data:`KNOWN_FLAGS`, a size that is a multiple of 4,
at least 16, inside the ACL and exactly its SID's end. One entry of any other type (compound,
object, callback, conditional, mandatory-label and resource-attribute entries) makes the whole
descriptor unknown, whatever the revision. A SID (2.4.2) has revision 1, at most 15 sub-authorities
and an identifier authority under 2**32. An empty DACL parses: it grants nobody.

Revision 3 is accepted on purpose beyond MS-DTYP, which allows 2 and 4 (``docs/work/M12-49.md``):
Samba's ``smbcacls`` makes such lists. A revision only limits the entry types of a list, and no
type is taken as known because of it: the one that revision 3 adds (0x04, compound) is unknown.

SID text (2.4.2.1) is canonical: ``S-1-<authority>-<sub>...``, every number in decimal without a
leading zero (:func:`sid_ok`). Nothing here does I/O.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass

ALLOW = 0x00
DENY = 0x01
OBJECT_INHERIT = 0x01
CONTAINER_INHERIT = 0x02
NO_PROPAGATE_INHERIT = 0x04
INHERIT_ONLY = 0x08
INHERITED = 0x10
KNOWN_FLAGS = OBJECT_INHERIT | CONTAINER_INHERIT | NO_PROPAGATE_INHERIT | INHERIT_ONLY | INHERITED
SE_DACL_PRESENT = 0x0004
SE_SELF_RELATIVE = 0x8000
MAX_DESCRIPTOR_BYTES = 65536
# Decision 10's bound: 36-byte entries (a SID with five sub-authorities, a domain account's) fill
# a 65536-byte ACL at 1820.
MAX_ACES = 1820
MAX_SUB_AUTHORITIES = 15
_HEADER = 20
_ACL_HEADER = 8
_ACE_HEADER = 8
_MIN_ACE = 16
_NUMBER = r"(?:0|[1-9][0-9]{0,9})"  # 2**32 - 1 has ten digits
_SID = re.compile(rf"S-1-{_NUMBER}(?:-{_NUMBER}){{0,{MAX_SUB_AUTHORITIES}}}", re.ASCII)


@dataclass(frozen=True)
class Ace:
    type: int
    flags: int
    mask: int
    sid: str


@dataclass(frozen=True)
class Descriptor:
    owner: str
    group: str
    dacl: tuple[Ace, ...]


def sid_ok(text: object) -> bool:
    """True for a SID in canonical text form whose numbers are in range."""
    if type(text) is not str or _SID.fullmatch(text) is None:
        return False
    return all(int(part) < 2**32 for part in text.split("-")[2:])


def _sid(data: bytes, offset: int, end: int) -> tuple[str, int] | None:
    """The SID at ``offset`` (ending at or before ``end``): its text and its length in bytes."""
    if offset + 8 > end:
        return None
    revision, count = data[offset], data[offset + 1]
    authority = int.from_bytes(data[offset + 2 : offset + 8], "big")
    length = 8 + 4 * count
    if revision != 1 or count > MAX_SUB_AUTHORITIES or authority >= 2**32:
        return None
    if offset + length > end:
        return None
    subs = struct.unpack_from(f"<{count}I", data, offset + 8)
    return "-".join(("S", "1", str(authority), *map(str, subs))), length


def _offset_ok(offset: int, size: int) -> bool:
    return offset % 4 == 0 and _HEADER <= offset < size


def _ace(data: bytes, offset: int, end: int) -> tuple[Ace, int] | None:
    if offset + _ACE_HEADER > end:
        return None
    ace_type, flags, size = struct.unpack_from("<BBH", data, offset)
    if ace_type not in (ALLOW, DENY) or flags & ~KNOWN_FLAGS:
        return None
    if size < _MIN_ACE or size % 4 or offset + size > end:
        return None
    (mask,) = struct.unpack_from("<I", data, offset + 4)
    sid = _sid(data, offset + _ACE_HEADER, offset + size)
    if sid is None or _ACE_HEADER + sid[1] != size:
        return None
    return Ace(ace_type, flags, mask, sid[0]), size


def _dacl(data: bytes, offset: int) -> tuple[Ace, ...] | None:
    if offset + _ACL_HEADER > len(data):
        return None
    revision, _sbz1, acl_size, count, _sbz2 = struct.unpack_from("<BBHHH", data, offset)
    end = offset + acl_size
    if revision not in (2, 3, 4) or acl_size < _ACL_HEADER or end > len(data) or count > MAX_ACES:
        return None
    aces: list[Ace] = []
    position = offset + _ACL_HEADER
    for _ in range(count):
        parsed = _ace(data, position, end)
        if parsed is None:
            return None
        aces.append(parsed[0])
        position += parsed[1]
    return tuple(aces)


def parse(data: object) -> Descriptor | None:
    """The descriptor's owner, group and DACL, or ``None`` (unknown)."""
    if type(data) is not bytes or not _HEADER <= len(data) <= MAX_DESCRIPTOR_BYTES:
        return None
    revision, _sbz1, control, owner, group, sacl, dacl = struct.unpack_from("<BBHIIII", data, 0)
    if revision != 1 or not control & SE_SELF_RELATIVE or not control & SE_DACL_PRESENT:
        return None
    size = len(data)
    if not (_offset_ok(owner, size) and _offset_ok(group, size) and _offset_ok(dacl, size)):
        return None
    if sacl and not _offset_ok(sacl, size):
        return None
    owner_sid = _sid(data, owner, size)
    group_sid = _sid(data, group, size)
    entries = _dacl(data, dacl)
    if owner_sid is None or group_sid is None or entries is None:
        return None
    return Descriptor(owner_sid[0], group_sid[0], entries)
