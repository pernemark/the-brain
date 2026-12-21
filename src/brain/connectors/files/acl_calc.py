"""Parser of the Linux ``system.posix_acl_access`` attribute value (pure; ``docs/work/M04-7.md``
criterion 5).

The value is untrusted input (D11): whoever controls the share chose it. Accepted is exactly the
``posix_acl_xattr`` format: a 4-byte little-endian version equal to 2, then whole 8-byte entries
(``u16`` tag, ``u16`` perm, ``u32`` id, little-endian), at most 8191 entries and 65536 bytes in
all. Anything else, and every case below, gives ``None`` (so the evidence is unknown):

- a tag other than ``USER_OBJ``, ``USER``, ``GROUP_OBJ``, ``GROUP``, ``MASK``, ``OTHER``, or a perm
  over 7;
- not exactly one ``USER_OBJ``, ``GROUP_OBJ`` and ``OTHER``; more than one ``MASK``; a ``USER`` or
  ``GROUP`` entry without a ``MASK``;
- a repeated id among the ``USER`` entries or among the ``GROUP`` entries, or a ``USER``/``GROUP``
  id of 4294967295.

The ids of the four object entries are ignored (the kernel writes 4294967295 there).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

VERSION = 2
USER_OBJ = 0x01
USER = 0x02
GROUP_OBJ = 0x04
GROUP = 0x08
MASK = 0x10
OTHER = 0x20
TAGS = (USER_OBJ, USER, GROUP_OBJ, GROUP, MASK, OTHER)
MAX_BYTES = 65536
MAX_ENTRIES = 8191
HEADER_BYTES = 4
ENTRY_BYTES = 8
UNDEFINED_ID = 4294967295
MAX_PERM = 7
_ENTRY = struct.Struct("<HHI")


@dataclass(frozen=True)
class Acl:
    """A parsed access ACL. ``users`` and ``groups`` are ``(id, perm)`` in the value's order;
    ``entries`` is every ``(tag, perm, id)`` exactly as stored."""

    user_obj: int
    group_obj: int
    other: int
    mask: int | None
    users: tuple[tuple[int, int], ...]
    groups: tuple[tuple[int, int], ...]
    entries: tuple[tuple[int, int, int], ...]


def _entries(value: bytes) -> tuple[tuple[int, int, int], ...] | None:
    if type(value) is not bytes or not HEADER_BYTES <= len(value) <= MAX_BYTES:
        return None
    body = len(value) - HEADER_BYTES
    if body % ENTRY_BYTES or body // ENTRY_BYTES > MAX_ENTRIES:
        return None
    if int.from_bytes(value[:HEADER_BYTES], "little") != VERSION:
        return None
    return tuple(_ENTRY.iter_unpack(value[HEADER_BYTES:]))


def _named(entries: tuple[tuple[int, int, int], ...], tag: int) -> tuple[tuple[int, int], ...]:
    return tuple((ident, perm) for kind, perm, ident in entries if kind == tag)


def _unique(named: tuple[tuple[int, int], ...]) -> bool:
    ids = [ident for ident, _ in named]
    return len(set(ids)) == len(ids) and UNDEFINED_ID not in ids


def parse(value: bytes) -> Acl | None:
    """The ACL ``value`` holds, or ``None`` when it is not exactly a valid access ACL."""
    entries = _entries(value)
    if entries is None:
        return None
    if any(tag not in TAGS or perm > MAX_PERM for tag, perm, _ in entries):
        return None
    counts = {tag: sum(1 for kind, _, _ in entries if kind == tag) for tag in TAGS}
    if counts[USER_OBJ] != 1 or counts[GROUP_OBJ] != 1 or counts[OTHER] != 1:
        return None
    if counts[MASK] > 1 or (counts[USER] + counts[GROUP] and not counts[MASK]):
        return None
    users, groups = _named(entries, USER), _named(entries, GROUP)
    if not _unique(users) or not _unique(groups):
        return None
    perms = {tag: perm for tag, perm, _ in entries}
    return Acl(
        user_obj=perms[USER_OBJ],
        group_obj=perms[GROUP_OBJ],
        other=perms[OTHER],
        mask=perms.get(MASK),
        users=users,
        groups=groups,
        entries=entries,
    )
