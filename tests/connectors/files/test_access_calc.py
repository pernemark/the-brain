"""The evidence calculation against a reference model (pure; ``docs/work/M04-7.md`` criterion 6).

Every fact is synthetic: ids from the model's universe, the host ``share.test``, mount lines
written here. ``evidence`` is checked for soundness (every user it grants, the model grants) on
every mode of one file, every combination of a two-level path over 24 modes and 20000 random ACL
chains, and for exactness on one node.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from brain.connectors.files import access_calc, mount_calc
from brain.connectors.files.backend import NodeAccess
from brain.core.connector_api import PermissionEvidence, Principal, check_namespaces
from tests.connectors.files import posix_model as model
from tests.connectors.files.acl_support import (
    HOST,
    IDENTITY,
    MOUNT_ID,
    ROOT_MOUNT_ID,
    acl,
    item,
    mode_of,
    mountinfo,
    mountinfo_line,
    node,
    top,
)

SEED = 4207
MODES_24 = (
    0o000, 0o001, 0o010, 0o100, 0o111, 0o400, 0o404, 0o440, 0o444, 0o500, 0o511, 0o550,
    0o555, 0o600, 0o604, 0o640, 0o644, 0o700, 0o701, 0o710, 0o711, 0o750, 0o751, 0o755,
)  # fmt: skip


def _evidence(nodes: Sequence[NodeAccess], share_nodes: int | None = None, **kw: object) -> object:
    share = len(nodes) - 1 if share_nodes is None else share_nodes  # all but "/" by default
    return access_calc.evidence(item(nodes, **kw), HOST, share)  # type: ignore[arg-type]


def _sound(nodes: Sequence[NodeAccess], share_nodes: int | None = None) -> bool:
    """Every user the evidence grants is granted by the model; True when evidence was given."""
    found = _evidence(nodes, share_nodes)
    if found is None:
        return False
    assert isinstance(found, frozenset)
    extra = model.granted(found, HOST) - model.allowed(nodes)
    assert not extra, (nodes, found)
    return True


def _file(mode: int, uid: int = 1002, gid: int = 300, **kw: object) -> NodeAccess:
    return node("file", uid, gid, mode, **kw)  # type: ignore[arg-type]


OPEN_ROOT = node("directory", 1000, 100, 0o711)


# --- soundness ---------------------------------------------------------------------------


def test_every_mode_of_one_file() -> None:
    given = 0
    for mode in range(0o1000):
        given += _sound([top(), OPEN_ROOT, _file(mode)])
    assert given > 100


def test_every_two_level_path_over_24_modes() -> None:
    given = 0
    for root_mode, dir_mode, file_mode in itertools.product(MODES_24, repeat=3):
        nodes = [
            top(),
            node("directory", 1000, 100, root_mode),
            node("directory", 1001, 200, dir_mode),
            _file(file_mode, 1004, 400),
        ]
        given += _sound(nodes, 3)
    assert given > 1000


PERMS = (0, 1, 4, 5, 7, 7, 7)  # biased towards granting, so that evidence is often given


def _perm(rng: random.Random) -> int:
    return rng.choice(PERMS)


def _random_node(rng: random.Random, kind: str) -> NodeAccess:
    uid = rng.choice([*model.USERS, 0, 1999])
    gid = rng.choice([*model.GROUPS, 0, 999])
    if rng.random() < 0.4:
        return node(kind, uid, gid, rng.randrange(0o1000))
    owner, group = _perm(rng), _perm(rng)
    other = 0 if rng.random() < 0.6 else _perm(rng)
    users: dict[int, int] = {}
    for _ in range(rng.randrange(5)):
        # At least one named-user id in ten is the node's owner uid.
        users[uid if rng.random() < 0.15 else rng.choice(model.USERS)] = _perm(rng)
    groups: dict[int, int] = {}
    for _ in range(rng.randrange(5)):
        # Some named-group ids are the owning gid.
        groups[gid if rng.random() < 0.15 else rng.choice(model.GROUPS)] = _perm(rng)
    named = bool(users or groups)
    mask = _perm(rng) if named or rng.random() < 0.5 else None
    value = acl(
        owner, group, other, mask=mask, users=list(users.items()), groups=list(groups.items())
    )
    return node(kind, uid, gid, mode_of(owner, group, other, mask), acl_value=value)


def test_random_acl_chains() -> None:
    rng = random.Random(SEED)
    given = granting = 0
    for _ in range(20000):
        nodes = [_random_node(rng, "directory") for _ in range(1 + rng.randrange(5))]
        nodes.append(_random_node(rng, "file"))
        share = 1 + rng.randrange(len(nodes) - 1)
        ok = _sound(nodes, share)
        given += ok
        if ok:
            found = _evidence(nodes, share)
            granting += bool(found)
    # With this seed about 1000 chains give evidence and about 250 of those grant someone.
    assert given > 800
    assert granting > 200


# --- exactness on one node -----------------------------------------------------------------


def _exact(file: NodeAccess) -> bool:
    nodes = [top(0o711), node("directory", 1000, 100, 0o711), file]
    found = _evidence(nodes)
    if found is None:
        return False
    assert isinstance(found, frozenset)
    assert model.granted(found, HOST) == model.allowed(nodes), file
    return True


def test_exact_on_every_mode_of_one_file() -> None:
    assert sum(_exact(_file(mode)) for mode in range(0o1000)) > 100


def test_exact_on_random_acls_of_one_file() -> None:
    rng = random.Random(SEED + 1)
    assert sum(_exact(_random_node(rng, "file")) for _ in range(5000)) > 500


# --- named cases ---------------------------------------------------------------------------

NON_MONOTONE: dict[str, NodeAccess] = {
    "0o044 owner denied": _file(0o044),
    "0o604 group denied": _file(0o604),
    "named user --- other r--": _file(
        mode_of(6, 4, 4, 4), acl_value=acl(6, 4, 4, mask=4, users=[(1003, 0)])
    ),
    "named group r-- named user ---": _file(
        mode_of(6, 0, 0, 4), acl_value=acl(6, 0, 0, mask=4, users=[(1003, 0)], groups=[(100, 4)])
    ),
    "mask removes r from a named group, other reads": _file(
        mode_of(6, 4, 4, 0), acl_value=acl(6, 4, 4, mask=0, groups=[(100, 4)])
    ),
}


@pytest.mark.parametrize("file", NON_MONOTONE.values(), ids=NON_MONOTONE.keys())
def test_non_monotone_cases_are_unknown(file: NodeAccess) -> None:
    assert _evidence([top(), OPEN_ROOT, file]) is None


def test_principal_strings() -> None:
    found = _evidence([top(), OPEN_ROOT, _file(0o644, 1000, 100)])
    # uid 0 and gid 0 search "/" and pass the root and the file through ``other`` (decision 4).
    assert found == frozenset(
        {
            "fs:uid/share.test/1000",
            "fs:gid/share.test/100",
            "fs:other/share.test",
            "fs:uid/share.test/0",
            "fs:gid/share.test/0",
        }
    )
    assert "public" not in found
    assert isinstance(found, frozenset)
    evidence = PermissionEvidence(found, datetime.now(UTC))
    check_namespaces(evidence, frozenset({"fs"}))
    for value in found:
        assert Principal(value).namespace == "fs"
    assert access_calc.uid(HOST, 7) == "fs:uid/share.test/7"
    assert access_calc.gid(HOST, 0) == "fs:gid/share.test/0"
    assert access_calc.uid(HOST, 10) == "fs:uid/share.test/10"


def test_an_empty_grant_is_nobody_not_unknown() -> None:
    found = _evidence([top(), OPEN_ROOT, _file(0o000)])
    assert found == frozenset()
    assert PermissionEvidence(frozenset(), datetime.now(UTC)).principals == frozenset()


def test_decision_4_other_on_a_directory_lets_every_principal_through() -> None:
    """A directory searchable by owner, group and other; a file readable by owner and group: the
    file's principals pass the directory through ``other`` (a plain intersection gives nobody)."""
    nodes = [top(), node("directory", 1000, 100, 0o111), _file(0o440, 1002, 300)]
    assert _evidence(nodes) == frozenset({"fs:uid/share.test/1002", "fs:gid/share.test/300"})


def test_decision_4_other_only_when_every_node_grants_it() -> None:
    nodes = [top(), node("directory", 1000, 100, 0o110), _file(0o444, 1000, 100)]
    assert _evidence(nodes) == frozenset({"fs:uid/share.test/1000", "fs:gid/share.test/100"})


def test_share_root_without_search_grants_nothing() -> None:
    nodes = [top(), node("directory", 1000, 100, 0o600), _file(0o644, 1000, 100)]
    assert _evidence(nodes) == frozenset()


def test_ancestor_above_root_without_search_grants_nothing() -> None:
    nodes = [top(), node("directory", 1000, 100, 0o600), OPEN_ROOT, _file(0o644, 1000, 100)]
    assert _evidence(nodes, 2) == frozenset()


def test_owner_named_twice_is_unknown() -> None:
    value = acl(0, 4, 0, mask=4, users=[(1002, 4)])
    file = _file(0o040, 1002, 300, acl_value=value)
    assert _evidence([top(), OPEN_ROOT, file]) is None
    owner = next(s for s in model.UNIVERSE if s.uid == 1002)
    assert not model.node_allows(file, owner, model.READ)
    directory = node(
        "directory", 1000, 100, 0o010, acl_value=acl(0, 1, 0, mask=1, users=[(1000, 1)])
    )
    assert _evidence([top(), OPEN_ROOT, directory, _file(0o644)], 3) is None


def test_decision_5_inputs_are_unknown() -> None:
    granting = [top(), OPEN_ROOT, _file(0o644)]
    assert _evidence(granting) is not None
    mismatch = _file(0o644, acl_value=acl(6, 4, 0, mask=4, groups=[(100, 4)]))  # other: 4 vs 0
    no_mask_mismatch = _file(0o664, acl_value=acl(6, 4, 4))  # group 6 vs owning group 4
    for file in (
        mismatch,
        no_mask_mismatch,
        _file(0o644, 4294967295),
        _file(0o644, 1002, 4294967295),
        _file(0o644, 65534),
        _file(0o644, 1002, 65534),
        _file(0o644, other_mechanism=True),
        _file(0o640, acl_value=acl(6, 4, 0, mask=4, groups=[(65534, 4)])),
        _file(0o640, acl_value=acl(6, 4, 0, mask=4, users=[(65534, 4)])),
        _file(0o644, acl_value=b"\x02\x00\x00\x00"),
    ):
        assert _evidence([top(), OPEN_ROOT, file]) is None, file
    # The kernel's overflow ids as read; 65534 stays refused even when they differ.
    assert _evidence([top(), OPEN_ROOT, _file(0o644, 5000)], overflow_uid=5000) is None
    assert _evidence([top(), OPEN_ROOT, _file(0o644, 1002, 5001)], overflow_gid=5001) is None
    assert _evidence([top(), OPEN_ROOT, _file(0o644, 65534)], overflow_uid=5000) is None
    assert _evidence([top(), OPEN_ROOT, _file(0o644)], overflow_uid=None) is not None
    assert _evidence([top(), OPEN_ROOT, _file(0o644, 65534)], overflow_uid=None) is None
    # Both overflow ids reported other than 65534: 65534 is still refused wherever it appears.
    both = {"overflow_uid": 5000, "overflow_gid": 5001}
    assert _evidence([top(), OPEN_ROOT, _file(0o644, 1002, 300)], **both) is not None
    for file in (
        _file(0o644, 65534, 300),
        _file(0o644, 1002, 65534),
        _file(0o640, 1002, 300, acl_value=acl(6, 4, 0, mask=4, users=[(65534, 4)])),
        _file(0o640, 1002, 300, acl_value=acl(6, 4, 0, mask=4, groups=[(65534, 4)])),
    ):
        assert _evidence([top(), OPEN_ROOT, file], **both) is None, file


def _chain(flag: int | None = None, mount_id: int = MOUNT_ID) -> list[NodeAccess]:
    """``/``, a directory above the root (1), the root, a directory below it (3), the file (4);
    the node at ``flag`` carries another mechanism, or the mount ``mount_id``."""
    kinds = ["directory"] * 4 + ["file"]
    modes = [0o755, 0o755, 0o711, 0o755, 0o644]
    return [
        node(
            kinds[i],
            0 if i == 0 else 1000,
            0 if i == 0 else 100,
            modes[i],
            other_mechanism=i == flag and mount_id == MOUNT_ID,
            mount_id=ROOT_MOUNT_ID if i == 0 else mount_id if i == flag else MOUNT_ID,
        )
        for i in range(5)
    ]


WHERE = {"the file": 4, "a directory below the root": 3, "an ancestor above the root": 1}


@pytest.mark.parametrize("index", WHERE.values(), ids=WHERE.keys())
def test_other_mechanism_anywhere_is_unknown(index: int) -> None:
    assert _evidence(_chain(), 3) is not None
    assert _evidence(_chain(index), 3) is None


def test_shape_is_checked() -> None:
    assert _evidence([top(), OPEN_ROOT, node("directory")]) is None
    assert _evidence([top(), _file(0o644), _file(0o644)]) is None
    assert _evidence([_file(0o644)], 1) is None
    assert _evidence([top(), OPEN_ROOT, _file(0o644)], 3) is None


# --- decision 9: identity maps and idmapped mounts -----------------------------------------


@pytest.mark.parametrize(
    "maps",
    [
        {"uid_map": "         0     100000      65536\n"},
        {"uid_map": IDENTITY + "         1          1          1\n"},
        {"gid_map": "         0     100000 4294967295\n"},
        {"uid_map": None},
        {"gid_map": None},
        {"uid_map": ""},
    ],
)
def test_maps_that_are_not_the_identity_are_unknown(maps: dict[str, Any]) -> None:
    nodes = [top(), OPEN_ROOT, _file(0o644)]
    assert _evidence(nodes) is not None
    assert _evidence(nodes, **maps) is None


IDMAPPED_ID = 77


@pytest.mark.parametrize("index", WHERE.values(), ids=WHERE.keys())
def test_an_idmapped_mount_anywhere_is_unknown(index: int) -> None:
    info = mountinfo(
        mountinfo_line(ROOT_MOUNT_ID),
        mountinfo_line(MOUNT_ID),
        mountinfo_line(IDMAPPED_ID, options="rw,idmapped"),
    )
    assert _evidence(_chain(), 3, info=info) is not None
    assert _evidence(_chain(index, IDMAPPED_ID), 3, info=info) is None


# --- decision 8: filesystem types ----------------------------------------------------------

TRUSTED = ["ext2", "ext3", "ext4", "xfs", "btrfs", "tmpfs"]
UNTRUSTED = [
    "cifs", "smb3", "fuse", "fuseblk", "fuse.sshfs", "nfs", "nfs4", "overlay", "9p",
    "virtiofs", "ceph", "ext4x", "EXT4",
]  # fmt: skip


def _typed(fstype: str) -> object:
    info = mountinfo(mountinfo_line(ROOT_MOUNT_ID, "overlay"), mountinfo_line(MOUNT_ID, fstype))
    return _evidence([top(), OPEN_ROOT, _file(0o644)], info=info)


@pytest.mark.parametrize("fstype", TRUSTED)
def test_trusted_types_give_evidence(fstype: str) -> None:
    assert _typed(fstype) is not None


@pytest.mark.parametrize("fstype", [*UNTRUSTED, "ext4 "])
def test_other_types_are_unknown(fstype: str) -> None:
    assert _typed(fstype) is None


def test_an_ancestor_on_overlay_counts_but_a_file_on_cifs_does_not() -> None:
    info = mountinfo(
        mountinfo_line(ROOT_MOUNT_ID, "overlay"),
        mountinfo_line(MOUNT_ID, "ext4"),
        mountinfo_line(88, "cifs"),
    )
    above = node("directory", 0, 0, 0o755, mount_id=ROOT_MOUNT_ID)  # "/" itself is on overlay
    assert _evidence([top(), above, OPEN_ROOT, _file(0o644)], 2, info=info) is not None
    on_cifs = node("file", 1002, 300, 0o644, mount_id=88)
    assert _evidence([top(), above, OPEN_ROOT, on_cifs], 2, info=info) is None
    root_on_cifs = node("directory", 1000, 100, 0o711, mount_id=88)
    assert _evidence([top(), above, root_on_cifs, _file(0o644)], 2, info=info) is None


# --- mount parsing ------------------------------------------------------------------------


def test_a_line_with_optional_fields() -> None:
    table = mount_calc.mounts(
        "36 35 98:0 /mnt1 /mnt2 rw,noatime master:1 shared:2 - ext3 /dev/x rw\n"
    )
    assert table is not None
    (mount,) = table
    assert (mount.mount_id, mount.fstype, mount.options) == (
        36,
        "ext3",
        frozenset({"rw", "noatime"}),
    )
    assert mount_calc.mounts("36 35 98:0 / /m rw - ext4 /dev/x rw\n") is not None


@pytest.mark.parametrize(
    "text",
    [
        "36 35 98:0 /mnt1 /mnt2 rw ext3 /dev/x rw\n",  # no "-"
        "36 35 98:0 /mnt1 rw - ext3 /dev/x rw\n",  # five fields before it
        "x6 35 98:0 /a /b rw - ext3 /dev/x rw\n",  # non-numeric id
        "036 35 98:0 /a /b rw - ext3 /dev/x rw\n",  # not canonical
        "36 35 98:0 /a /b rw -\n",  # no type
        "36 35 98:0 /a /b rw  - ext3 /dev/x rw\n",  # an empty field
        "\n",
        mountinfo_line(1) + "\n" + mountinfo_line(2),
    ],
)
def test_malformed_mountinfo(text: str) -> None:
    assert mount_calc.mounts(text) is None
    assert mount_calc.mount_of(mount_calc.mounts(text), 36) is None


def test_mount_lookup() -> None:
    table = mount_calc.mounts(mountinfo_line(1) + mountinfo_line(2) + mountinfo_line(2, "xfs"))
    assert mount_calc.mount_of(table, 1) is not None
    assert mount_calc.mount_of(table, 2) is None  # two lines with the id
    assert mount_calc.mount_of(table, 3) is None
    assert mount_calc.mount_of(table, None) is None
    assert mount_calc.mount_of(None, 1) is None
    nodes = [top(), OPEN_ROOT, _file(0o644)]
    assert (
        _evidence(nodes, info=mountinfo_line(ROOT_MOUNT_ID) + mountinfo_line(MOUNT_ID) * 2) is None
    )
    assert _evidence([top(), OPEN_ROOT, _file(0o644, mount_id=None)]) is None
    assert _evidence([top(), OPEN_ROOT, _file(0o644, mount_id=999)]) is None


def test_idmapped_is_an_exact_option_token() -> None:
    def idmapped(line: str) -> bool:
        table = mount_calc.mounts(line)
        assert table is not None
        return table[0].idmapped

    assert idmapped("5 1 8:1 / /m rw,idmapped - ext4 /dev/x rw\n")
    assert idmapped("5 1 8:1 / /m idmapped,rw - ext4 /dev/x rw\n")
    assert not idmapped("5 1 8:1 / /m rw,noidmapped-x - ext4 /dev/x rw\n")
    assert not idmapped("5 1 8:1 / /m rw - ext4 /dev/x rw,idmapped\n")  # a super option
    nodes = [top(), OPEN_ROOT, _file(0o644)]
    no = mountinfo_line(ROOT_MOUNT_ID) + mountinfo_line(MOUNT_ID, options="rw,noidmapped-x")
    assert _evidence(nodes, info=no) is not None
    yes = mountinfo_line(ROOT_MOUNT_ID) + mountinfo_line(MOUNT_ID, options="rw,idmapped")
    assert _evidence(nodes, info=yes) is None
    spaced = mountinfo_line(ROOT_MOUNT_ID) + f"{MOUNT_ID} 1 8:1 / /m rw idmapped - ext4 /dev/x rw\n"
    assert _evidence(nodes, info=spaced) is not None  # "idmapped" here is an optional field


def test_proc_texts() -> None:
    assert mount_calc.identity_map(IDENTITY)
    assert mount_calc.identity_map("0 0 4294967295")
    assert not mount_calc.identity_map(IDENTITY * 2)
    assert mount_calc.fdinfo_mount_id("pos:\t0\nflags:\t02\nmnt_id:\t28\nino:\t5\n") == 28
    for bad in ("mnt_id:\t28\nmnt_id:\t28\n", "mnt_id:\tx\n", "mnt_id:\t\n", "pos:\t0\n", None):
        assert mount_calc.fdinfo_mount_id(bad) is None
    assert mount_calc.fdinfo_mount_id("mnt_id:\t2 8\n") is None
    assert mount_calc.decimal_line("65534\n") == 65534
    for bad in ("65534", "65534\n\n", " 65534\n", "x\n", "", None, "99999999999\n"):
        assert mount_calc.decimal_line(bad) is None
