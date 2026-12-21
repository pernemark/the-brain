"""A test-only reference model of the kernel's POSIX access check (``docs/work/M04-7.md``
criterion 6).

``fs/namei.c`` ``acl_permission_check`` and ``fs/posix_acl.c`` ``posix_acl_permission`` as
``acl(5)`` documents them, without privileged bypass: the owner entry if the subject owns the
node; else a named-user entry for its uid (masked); else, if any group-class entry (owning group
or named group, masked) matches one of its groups, granted when any matching one grants and denied
otherwise; else ``other``. The ACL value is decoded here independently of ``acl_calc``.

The universe is synthetic: seven users with overlapping group memberships. A subject's principals
are as decision 1 states: its ``fs:uid``, one ``fs:gid`` per group, and ``fs:other/<host>``.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass

from brain.connectors.files.backend import NodeAccess

USER_OBJ, USER, GROUP_OBJ, GROUP, MASK, OTHER = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
READ, SEARCH = 4, 1


@dataclass(frozen=True)
class Subject:
    uid: int
    groups: frozenset[int]


UNIVERSE = (
    Subject(1000, frozenset({100, 200})),
    Subject(1001, frozenset({100})),
    Subject(1002, frozenset({200, 300})),
    Subject(1003, frozenset({300})),
    Subject(1004, frozenset({100, 300, 400})),
    Subject(1005, frozenset({400})),
    Subject(1006, frozenset({500})),
)
USERS = tuple(s.uid for s in UNIVERSE)
GROUPS = (100, 200, 300, 400, 500)


def _decode(value: bytes) -> list[tuple[int, int, int]]:
    return list(struct.iter_unpack("<HHI", value[4:]))


def node_allows(node: NodeAccess, subject: Subject, bit: int) -> bool:
    if node.acl is None:
        if subject.uid == node.uid:
            return bool(node.mode >> 6 & bit)
        if node.gid in subject.groups:
            return bool(node.mode >> 3 & bit)
        return bool(node.mode & bit)
    entries = _decode(node.acl)
    masks = [perm for tag, perm, _ in entries if tag == MASK]
    mask = masks[0] if masks else 7
    if subject.uid == node.uid:
        return any(tag == USER_OBJ and perm & bit for tag, perm, _ in entries)
    for tag, perm, ident in entries:
        if tag == USER and ident == subject.uid:
            return bool(perm & mask & bit)
    matched = False
    for tag, perm, ident in entries:
        owning = tag == GROUP_OBJ and node.gid in subject.groups
        named = tag == GROUP and ident in subject.groups
        if owning or named:
            matched = True
            if perm & mask & bit:
                return True
    if matched:
        return False
    return any(tag == OTHER and perm & bit for tag, perm, _ in entries)


def chain_allows(nodes: Sequence[NodeAccess], subject: Subject) -> bool:
    """Search on every directory and read on the file (the last node)."""
    return all(
        node_allows(n, subject, READ if i == len(nodes) - 1 else SEARCH)
        for i, n in enumerate(nodes)
    )


def principals(subject: Subject, host: str) -> frozenset[str]:
    found = {f"fs:uid/{host}/{subject.uid}", f"fs:other/{host}"}
    found |= {f"fs:gid/{host}/{g}" for g in subject.groups}
    return frozenset(found)


def granted(evidence: frozenset[str], host: str) -> frozenset[int]:
    """The users of the universe that hold any principal in the evidence."""
    return frozenset(s.uid for s in UNIVERSE if principals(s, host) & evidence)


def allowed(nodes: Sequence[NodeAccess]) -> frozenset[int]:
    """The users of the universe the model lets read the file."""
    return frozenset(s.uid for s in UNIVERSE if chain_allows(nodes, s))
