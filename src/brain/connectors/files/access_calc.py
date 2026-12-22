"""A file's permission evidence from the facts of ``ShareBackend.access`` (pure;
``docs/work/M04-7.md`` decisions 1 and 3 to 9, criterion 6).

:func:`evidence` gives the principal strings, or ``None`` when the evidence is unknown (D5: the
connector then raises ``PermissionUnknown``). The empty set means nobody.

Per node, for one permission bit (``r`` of the file, ``x`` of each directory), the grant set
follows the kernel's access check: owner entry, then named users (masked), then the group class
(owning group and named groups, masked; any matching entry that grants grants), then other.
Principals add access and cannot express a denial, so a node is unknown (non-monotone) when
``other`` grants and the owner, a named user or a group-class entry does not, or when a
group-class entry grants and the owner or a named user does not. Without an ACL the mode bits are
the owner, owning-group and other entries; with one, its owner, other and mask (or owning-group
when there is no mask) entries must equal the mode bits read on the same descriptor.

Across nodes (decision 4): a principal is in the evidence when every node's set holds it or holds
``fs:other/<host>``; ``fs:other/<host>`` itself only when every set holds it. This may grant less
than the kernel, never more.
"""

from __future__ import annotations

from collections.abc import Iterable

from brain.connectors.files import acl_calc, mount_calc
from brain.connectors.files.backend import ItemAccess, NodeAccess

READ = 4
SEARCH = 1
MAX_ID = 4294967295
DEFAULT_OVERFLOW = 65534
MAX_MODE = 0o777


def uid(host: str, ident: int) -> str:
    return f"fs:uid/{host}/{ident}"


def gid(host: str, ident: int) -> str:
    return f"fs:gid/{host}/{ident}"


def other(host: str) -> str:
    return f"fs:other/{host}"


def refused_ids(access: ItemAccess) -> frozenset[int]:
    """Ids never mapped to a principal: the undefined id and the kernel's overflow ids."""
    overflow = (access.overflow_uid, access.overflow_gid)
    return frozenset({MAX_ID, DEFAULT_OVERFLOW}) | {
        DEFAULT_OVERFLOW if value is None else value for value in overflow
    }


def _id_ok(value: object, refused: frozenset[int]) -> bool:
    return type(value) is int and 0 <= value <= MAX_ID and value not in refused


def _bits(mode: int) -> tuple[int, int, int]:
    return mode >> 6 & 7, mode >> 3 & 7, mode & 7


class _Entries:
    """One node's entries for the access check, from the mode bits or from its ACL."""

    def __init__(self, node: NodeAccess, acl: acl_calc.Acl | None) -> None:
        self.owner = node.mode >> 6 & 7
        self.other = node.mode & 7
        self.mask: int | None = None
        self.users: tuple[tuple[int, int], ...] = ()
        self.groups: tuple[tuple[int, int], ...] = ((node.gid, node.mode >> 3 & 7),)
        if acl is not None:
            self.mask = acl.mask
            self.users = acl.users
            self.groups = ((node.gid, acl.group_obj), *acl.groups)

    def effective(self, perm: int) -> int:
        return perm if self.mask is None else perm & self.mask


def _entries(node: NodeAccess, refused: frozenset[int]) -> _Entries | None:
    if node.other_mechanism or not _id_ok(node.uid, refused) or not _id_ok(node.gid, refused):
        return None
    if type(node.mode) is not int or not 0 <= node.mode <= MAX_MODE:
        return None
    if node.acl is None:
        return _Entries(node, None)
    acl = acl_calc.parse(node.acl)
    if acl is None:
        return None
    group_bits = acl.group_obj if acl.mask is None else acl.mask
    if (acl.user_obj, group_bits, acl.other) != _bits(node.mode):
        return None  # the ACL disagrees with the mode bits read on the same descriptor
    named = [ident for ident, _ in (*acl.users, *acl.groups)]
    if not all(_id_ok(ident, refused) for ident in named):
        return None
    if any(ident == node.uid for ident, _ in acl.users):
        return None  # the kernel matches the owner entry first and never uses this one
    return _Entries(node, acl)


def node_grants(
    node: NodeAccess, bit: int, host: str, refused: frozenset[int]
) -> frozenset[str] | None:
    """The principals one node grants ``bit`` to, or ``None`` when unknown (decisions 3, 5)."""
    entries = _entries(node, refused)
    if entries is None:
        return None
    owner = bool(entries.owner & bit)
    everyone = bool(entries.other & bit)
    users = [(ident, bool(entries.effective(perm) & bit)) for ident, perm in entries.users]
    groups = [(ident, bool(entries.effective(perm) & bit)) for ident, perm in entries.groups]
    users_all = all(granted for _, granted in users)
    groups_all = all(granted for _, granted in groups)
    if everyone and not (owner and users_all and groups_all):
        return None
    if any(granted for _, granted in groups) and not (owner and users_all):
        return None
    found = {uid(host, ident) for ident, granted in users if granted}
    found |= {gid(host, ident) for ident, granted in groups if granted}
    if owner:
        found.add(uid(host, node.uid))
    if everyone:
        found.add(other(host))
    return frozenset(found)


def combine(sets: Iterable[frozenset[str]], host: str) -> frozenset[str]:
    """Decision 4: in every set, or ``other`` in that set; ``other`` only when in every set."""
    every = list(sets)
    everyone = other(host)
    candidates = frozenset().union(*every) - {everyone}
    found = {p for p in candidates if all(p in s or everyone in s for s in every)}
    if all(everyone in s for s in every):
        found.add(everyone)
    return frozenset(found)


def mounts_ok(access: ItemAccess, share_nodes: int) -> bool:
    """Decisions 8 and 9: identity maps, every node's mount known and not idmapped, and every node
    from the share root down to the file on a trusted local filesystem type."""
    if not mount_calc.identity_map(access.uid_map) or not mount_calc.identity_map(access.gid_map):
        return False
    table = mount_calc.mounts(access.mountinfo)
    first_share = len(access.nodes) - share_nodes
    for index, node in enumerate(access.nodes):
        mount = mount_calc.mount_of(table, node.mount_id)
        if mount is None or mount.idmapped:
            return False
        if index >= first_share and not mount.trusted:
            return False
    return True


def root_trusted(access: ItemAccess) -> bool:
    """``docs/work/M04-8.md`` decision 6: the root (the last node of ``root_access``) is a directory
    whose mount is known, not idmapped, and of a trusted local filesystem type."""
    nodes = access.nodes
    if not nodes or any(node.kind != "directory" for node in nodes):
        return False
    mount = mount_calc.mount_of(mount_calc.mounts(access.mountinfo), nodes[-1].mount_id)
    return mount is not None and not mount.idmapped and mount.trusted


def _shape_ok(access: ItemAccess, share_nodes: int) -> bool:
    nodes = access.nodes
    if type(share_nodes) is not int or share_nodes < 1 or len(nodes) < share_nodes + 1:
        return False
    if nodes[-1].kind != "file":
        return False
    return all(node.kind == "directory" for node in nodes[:-1])


def evidence(access: ItemAccess, host: str, share_nodes: int) -> frozenset[str] | None:
    """The principals that may read the file, or ``None`` when unknown. ``share_nodes`` is the
    number of nodes from the share root to the file (the path's length plus one)."""
    if not _shape_ok(access, share_nodes) or not mounts_ok(access, share_nodes):
        return None
    refused = refused_ids(access)
    sets: list[frozenset[str]] = []
    for node in access.nodes:
        grants = node_grants(node, READ if node.kind == "file" else SEARCH, host, refused)
        if grants is None:
            return None
        sets.append(grants)
    return combine(sets, host)
