"""NT evidence against a reference model (``docs/work/M04-20.md`` criterion 8, decisions 11 and
12; ``docs/work/M12-49.md`` criterion 4; pure).

:func:`model_grants` is the MS-DTYP 2.5.3.2 access check as written, for one subject without
privileges: the desired access (``FILE_READ_DATA`` on the file, ``FILE_TRAVERSE`` on a directory)
is already specific, so the file generic mapping leaves it unchanged; an entry's mask is matched
against it as stored, so generic bits held in an entry match nothing. Entries with
``INHERIT_ONLY`` are skipped; a deny entry naming a held SID and a still-wanted bit refuses; an
allow entry clears the bits it holds; an empty DACL refuses and a NULL DACL grants. The share
admits a subject whose token meets the declared set. The model knows no ACL revision: it reads each
descriptor's twin of revision 2, while the calculation gets a revision drawn for each node. Every
SID is synthetic or well known.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from brain.connectors.files import nt_calc, sd_calc
from brain.core.connector_api import PermissionEvidence, Principal, check_namespaces
from tests.connectors.files import nt_encode as nt
from tests.connectors.files.nt_encode import allow, deny

HOST = "share.test"
READ = nt_calc.FILE_READ_DATA
TRAVERSE = nt_calc.FILE_TRAVERSE
INHERIT_ONLY = sd_calc.INHERIT_ONLY
INHERITED = sd_calc.INHERITED
OWNER = nt.user(1000)
UNIVERSAL = (nt.EVERYONE, nt.NETWORK, nt.AUTHENTICATED)
USERS = [nt.user(1001 + i) for i in range(7)]
GROUPS = [nt.user(2001 + i) for i in range(4)]
BUILTIN_USERS = "S-1-5-32-545"
NOBODY = "S-1-5-21-9-9-9-500"  # an account no subject of the universe is
DEPENDENT = ["S-1-5-4", "S-1-3-0", "S-1-3-4", "S-1-5-10", "S-1-5-64-10", "S-1-18-1", "S-1-2-0"]


@dataclass(frozen=True)
class Subject:
    sid: str
    groups: frozenset[str] = field(default_factory=frozenset)

    @property
    def token(self) -> frozenset[str]:
        return frozenset({self.sid, *self.groups, *UNIVERSAL})


# Seven users with overlapping groups; every one holds the three universal SIDs.
SUBJECTS = [
    Subject(USERS[0], frozenset({GROUPS[0], GROUPS[1]})),
    Subject(USERS[1], frozenset({GROUPS[1], GROUPS[2]})),
    Subject(USERS[2], frozenset({GROUPS[2], BUILTIN_USERS})),
    Subject(USERS[3], frozenset({GROUPS[0], GROUPS[3], BUILTIN_USERS})),
    Subject(USERS[4], frozenset({GROUPS[3]})),
    Subject(USERS[5]),
    Subject(USERS[6], frozenset({GROUPS[0], GROUPS[1], GROUPS[2], GROUPS[3]})),
]


def model_node(token: frozenset[str], data: bytes | None, desired: int) -> bool:
    """MS-DTYP 2.5.3.2 for one node, without privileges (the owner's implicit rights are
    ``READ_CONTROL`` and ``WRITE_DAC``, never read or traverse)."""
    assert data is not None
    parsed = _decode(data)
    if parsed is None:  # a NULL DACL
        return True
    remaining = desired
    for entry in parsed:
        if entry.flags & INHERIT_ONLY or entry.sid not in token:
            continue
        if entry.type == nt.DENY and entry.mask & remaining:
            return False
        if entry.type == nt.ALLOW:
            remaining &= ~entry.mask
        if remaining == 0:
            return True
    return remaining == 0


def _decode(data: bytes) -> list[nt.Ace] | None:
    """The DACL of a descriptor this module encoded (``None`` for a NULL DACL)."""
    parsed = sd_calc.parse(_twin(data))
    if parsed is not None:
        return [nt.Ace(a.type, a.flags, a.mask, a.sid) for a in parsed.dacl]
    return None


def _twin(data: bytes) -> bytes:
    """``data`` with ACL revision 2 (as it is for a NULL DACL)."""
    return data if data[16:20] == bytes(4) else nt.with_revision(data, 2)


def model_grants(subject: Subject, share_access: list[str], dirs: list[bytes], file: bytes) -> bool:
    token = subject.token
    if not token & set(share_access):
        return False
    if not all(model_node(token, d, TRAVERSE) for d in dirs):
        return False
    return model_node(token, file, READ)


def evidence_users(principals: frozenset[str]) -> set[str]:
    sids = {p.removeprefix(f"fs:sid/{HOST}/") for p in principals}
    return {s.sid for s in SUBJECTS if s.token & sids}


def run(share_access: list[str] | None, dirs: list[bytes], file: bytes) -> frozenset[str] | None:
    nodes: list[tuple[str, bytes | None]] = [("directory", d) for d in dirs]
    nodes.append(("file", file))
    return nt_calc.evidence(nodes, HOST, share_access)


def sd(*aces: nt.Ace) -> bytes:
    return nt.descriptor(OWNER, OWNER, list(aces))


OPEN_DIR = sd(allow(nt.EVERYONE, TRAVERSE))
ALL = [nt.EVERYONE]

# --- soundness and exactness against the model -----------------------------------------------

MASKS = [
    READ,
    TRAVERSE,
    READ | TRAVERSE,
    0x2,
    0x80,
    0x1F01FF,
    0x1200A9,
    0x120089,
    nt_calc.GENERIC_READ,
    nt_calc.GENERIC_ALL,
    nt_calc.GENERIC_EXECUTE,
    nt_calc.GENERIC_WRITE,
    nt_calc.MAXIMUM_ALLOWED,
    nt_calc.ACCESS_SYSTEM_SECURITY | READ,
]
FLAGS = [0, 0, 0, INHERITED, INHERIT_ONLY | 0x3, 0x3, 0x1]
SIDS = [*USERS, *GROUPS, *UNIVERSAL, BUILTIN_USERS, NOBODY, *DEPENDENT]


def _random_descriptor(rng: random.Random, allow_only: bool = False, bit: int = 0) -> bytes:
    if rng.random() < 0.03:
        return nt.descriptor(OWNER, OWNER, None)  # NULL DACL
    aces = []
    for _ in range(rng.randrange(0, 7) if rng.random() < 0.5 else rng.randrange(0, 3)):
        kind = nt.ALLOW if allow_only or rng.random() < 0.8 else nt.DENY
        # Mostly plain masks and SIDs, so that enough chains are known to test.
        mask = rng.choice(MASKS[:8] if rng.random() < 0.85 else MASKS)
        sid = rng.choice(SIDS[: -len(DEPENDENT)] if rng.random() < 0.9 else SIDS)
        aces.append(nt.Ace(kind, rng.choice(FLAGS), mask, sid))
    if bit and rng.random() < 0.6:  # a node that grants its bit to someone
        aces.insert(rng.randrange(len(aces) + 1), allow(rng.choice(SIDS[:13]), bit))
    return nt.descriptor(OWNER, OWNER, aces, revision=rng.choice((2, 3, 4)))


def _known(share: list[str], dirs: list[bytes], file: bytes) -> frozenset[str] | None:
    """The evidence, having checked that it is the one of the same chain with revision 2 alone."""
    result = run(share, dirs, file)
    assert result == run(share, [_twin(d) for d in dirs], _twin(file))
    return result


def test_soundness_on_random_chains() -> None:
    rng = random.Random(1_20_2026)
    known = granted = 0
    for _ in range(20_000):
        share = rng.sample([*USERS, *GROUPS, nt.EVERYONE, BUILTIN_USERS], rng.randrange(1, 4))
        dirs = [_random_descriptor(rng, bit=TRAVERSE) for _ in range(1 + rng.randrange(0, 5))]
        file = _random_descriptor(rng, bit=READ)
        result = _known(share, dirs, file)
        if result is None:
            continue  # nothing is asserted when the calculation is unknown
        known += 1
        users = evidence_users(result)
        granted += len(users)
        for subject in SUBJECTS:
            if subject.sid in users:
                assert model_grants(subject, share, dirs, file), (subject, share)
    assert known > 1000
    assert granted > 500  # the run grants someone often enough to mean something


def test_exactness_for_one_file_under_an_open_root() -> None:
    rng = random.Random(7)
    checked = 0
    for _ in range(5_000):
        file = _random_descriptor(rng, allow_only=True)
        result = _known(ALL, [OPEN_DIR], file)
        if result is None:
            continue
        checked += 1
        expected = {s.sid for s in SUBJECTS if model_grants(s, ALL, [OPEN_DIR], file)}
        assert evidence_users(result) == expected
    assert checked > 1000


# --- named cases ----------------------------------------------------------------------------


def users_of(
    file: bytes, dirs: list[bytes] | None = None, share: list[str] | None = None
) -> set[str] | None:
    result = run(ALL if share is None else share, [OPEN_DIR] if dirs is None else dirs, file)
    return None if result is None else evidence_users(result)


def test_a_deny_for_read_before_or_after_an_allow_is_unknown() -> None:
    assert users_of(sd(deny(USERS[0], READ), allow(nt.EVERYONE, READ))) is None
    assert users_of(sd(allow(nt.EVERYONE, READ), deny(USERS[0], READ))) is None


def test_a_deny_for_write_only_is_not_unknown() -> None:
    assert users_of(sd(deny(USERS[0], 0x2), allow(GROUPS[0], READ))) == {
        USERS[0],
        USERS[3],
        USERS[6],
    }


@pytest.mark.parametrize(
    ("node", "mask"),
    [
        ("file", nt_calc.GENERIC_READ),
        ("file", nt_calc.GENERIC_ALL),
        ("directory", nt_calc.GENERIC_EXECUTE),
        ("directory", nt_calc.GENERIC_READ),
    ],
)
def test_an_applied_generic_allow_is_unknown_and_the_model_grants_nobody(
    node: str, mask: int
) -> None:
    held = sd(allow(nt.EVERYONE, mask))
    file, dirs = (held, [OPEN_DIR]) if node == "file" else (sd(allow(nt.EVERYONE, READ)), [held])
    assert users_of(file, dirs) is None
    assert not any(model_grants(s, ALL, dirs, file) for s in SUBJECTS)


def test_an_inherit_only_generic_allow_is_ignored() -> None:
    file = sd(allow(nt.EVERYONE, nt_calc.GENERIC_READ, INHERIT_ONLY | 0x3), allow(GROUPS[3], READ))
    assert users_of(file) == {USERS[3], USERS[4], USERS[6]}


def test_an_applied_generic_deny_is_unknown() -> None:
    assert users_of(sd(deny(USERS[0], nt_calc.GENERIC_WRITE), allow(nt.EVERYONE, READ))) is None


@pytest.mark.parametrize("sid", ["S-1-5-4", "S-1-5-64-10", "S-1-18-1", "S-1-2-0", "S-1-5-14"])
def test_an_applying_allow_for_a_logon_type_sid_is_unknown(sid: str) -> None:
    assert users_of(sd(allow(sid, READ), allow(GROUPS[0], READ))) is None


def test_an_inherit_only_deny_is_ignored_and_an_inherited_deny_is_not() -> None:
    assert users_of(sd(deny(USERS[0], READ, INHERIT_ONLY | 0x1), allow(USERS[0], READ))) == {
        USERS[0]
    }
    assert users_of(sd(deny(USERS[0], READ, INHERITED), allow(USERS[1], READ))) is None


def test_creator_owner_inherit_only_is_ignored_and_applying_is_unknown() -> None:
    assert users_of(sd(allow("S-1-3-0", READ, INHERIT_ONLY | 0x3), allow(USERS[2], READ))) == {
        USERS[2]
    }
    assert users_of(sd(allow("S-1-3-0", READ), allow(USERS[2], READ))) is None


@pytest.mark.parametrize("sid", ["S-1-3-4", "S-1-5-10"])
def test_owner_rights_and_principal_self_are_unknown(sid: str) -> None:
    assert users_of(sd(allow(sid, READ))) is None


def test_an_empty_dacl_gives_nobody() -> None:
    result = run(ALL, [OPEN_DIR], sd())
    assert result == frozenset()


def test_a_null_dacl_is_unknown() -> None:
    assert users_of(nt.descriptor(OWNER, OWNER, None)) is None
    assert users_of(sd(allow(nt.EVERYONE, READ)), [nt.descriptor(OWNER, OWNER, None)]) is None


def test_traverse_to_everyone_and_read_to_network_give_every_user() -> None:
    result = run(ALL, [OPEN_DIR], sd(allow(nt.NETWORK, READ)))
    assert result == frozenset(f"fs:sid/{HOST}/{s}" for s in UNIVERSAL)
    assert evidence_users(result) == {s.sid for s in SUBJECTS}


def test_a_share_set_of_one_group_narrows_everyone_to_that_group() -> None:
    result = run([GROUPS[1]], [OPEN_DIR], sd(allow(nt.EVERYONE, READ)))
    assert result == frozenset({f"fs:sid/{HOST}/{GROUPS[1]}"})
    assert evidence_users(result) == {USERS[0], USERS[1], USERS[6]}


def test_a_directory_without_traverse_for_a_group_drops_it() -> None:
    root = sd(allow(GROUPS[0], TRAVERSE), allow(GROUPS[2], TRAVERSE))
    below = sd(allow(GROUPS[2], TRAVERSE | READ))
    assert users_of(sd(allow(nt.EVERYONE, READ)), [root, below]) == {USERS[1], USERS[2], USERS[6]}


def test_without_share_access_the_evidence_is_unknown() -> None:
    assert run(None, [OPEN_DIR], sd(allow(nt.EVERYONE, READ))) is None
    assert run([], [OPEN_DIR], sd(allow(nt.EVERYONE, READ))) is None


def test_the_owner_without_an_entry_gets_nothing() -> None:
    file = nt.descriptor(USERS[5], USERS[5], [allow(USERS[0], READ)])
    assert users_of(file) == {USERS[0]}


def test_the_universal_rule() -> None:
    """A set that meets the universal SIDs holds all three: Authenticated Users on the file and
    Everyone on the share give every user, through any of the three principals."""
    result = run(
        [nt.AUTHENTICATED], [sd(allow(nt.NETWORK, TRAVERSE))], sd(allow(nt.EVERYONE, READ))
    )
    assert result == frozenset(f"fs:sid/{HOST}/{s}" for s in UNIVERSAL)


def test_the_share_node_and_the_root_traversal_are_intersected() -> None:
    file = sd(allow(nt.EVERYONE, READ))
    assert users_of(file, share=[USERS[4]]) == {USERS[4]}
    closed_root = sd(allow(USERS[5], TRAVERSE))
    assert users_of(file, [closed_root]) == {USERS[5]}
    assert users_of(file, [closed_root], share=[USERS[4]]) == set()


def test_unknown_for_a_missing_or_unparsable_descriptor_or_a_bad_shape() -> None:
    good = sd(allow(nt.EVERYONE, READ))
    assert nt_calc.evidence([("directory", None), ("file", good)], HOST, ALL) is None
    assert nt_calc.evidence([("directory", OPEN_DIR), ("file", b"\x01")], HOST, ALL) is None
    assert nt_calc.evidence([("file", good)], HOST, ALL) is None
    assert nt_calc.evidence([("directory", OPEN_DIR), ("directory", good)], HOST, ALL) is None
    assert nt_calc.evidence([("file", good), ("file", good)], HOST, ALL) is None
    assert nt_calc.evidence([("directory", OPEN_DIR), ("file", good)], HOST, ["s-1-1-0"]) is None


# --- principals -------------------------------------------------------------------------------


def test_principal_strings_pass_the_core() -> None:
    text = "fs:sid/share.test/S-1-5-21-1-2-3-1001"
    assert nt_calc.principal("share.test", "S-1-5-21-1-2-3-1001") == text
    assert Principal(text).namespace == "fs"
    check_namespaces(PermissionEvidence(frozenset({text}), datetime.now(UTC)), frozenset({"fs"}))


def test_the_connector_never_emits_public() -> None:
    result = run(ALL, [OPEN_DIR], sd(allow(nt.EVERYONE, READ)))
    assert result is not None
    assert all(p.startswith(f"fs:sid/{HOST}/") for p in result)
    assert "public" not in result
