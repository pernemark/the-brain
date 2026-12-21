"""The ACL parser (pure; ``docs/work/M04-7.md`` criterion 5). Synthetic values only."""

from __future__ import annotations

import itertools
import random
import struct

import pytest
from tests.connectors.files.acl_support import (
    GROUP,
    GROUP_OBJ,
    MASK,
    OTHER,
    UNDEFINED,
    USER,
    USER_OBJ,
    acl,
    encode,
)

from brain.connectors.files import acl_calc

SEED = 20261221
VALID = acl(6, 4, 4, mask=6, users=[(1001, 4), (1002, 6)], groups=[(100, 4), (5001, 2)])


def _base(*extra: tuple[int, int, int], mask: bool = False) -> list[tuple[int, int, int]]:
    entries = [(USER_OBJ, 6, UNDEFINED), *extra, (GROUP_OBJ, 4, UNDEFINED)]
    if mask:
        entries.append((MASK, 7, UNDEFINED))
    entries.append((OTHER, 0, UNDEFINED))
    return entries


@pytest.mark.parametrize(
    ("users", "groups", "mask"),
    [
        ((), (), False),
        ((), (), True),
        (((1001, 4),), (), True),
        ((), ((100, 5),), True),
        (((1001, 7), (1002, 0)), ((100, 1), (200, 2)), True),
    ],
)
def test_a_valid_value_per_tag_combination(
    users: tuple[tuple[int, int], ...], groups: tuple[tuple[int, int], ...], mask: bool
) -> None:
    value = acl(7, 5, 1, mask=3 if mask else None, users=users, groups=groups)
    parsed = acl_calc.parse(value)
    assert parsed is not None
    assert (parsed.user_obj, parsed.group_obj, parsed.other) == (7, 5, 1)
    assert parsed.mask == (3 if mask else None)
    assert parsed.users == tuple(sorted(users))
    assert parsed.groups == tuple(sorted(groups))
    assert encode(parsed.entries) == value


def test_object_entry_ids_are_ignored() -> None:
    value = encode([(USER_OBJ, 6, 1), (GROUP_OBJ, 4, 2), (OTHER, 4, 3)])
    parsed = acl_calc.parse(value)
    assert parsed is not None
    assert parsed.users == ()
    assert parsed.groups == ()


REFUSED: dict[str, bytes] = {
    "empty": b"",
    "version only": struct.pack("<I", 2),
    "version 1": encode(_base(), version=1),
    "version 3": encode(_base(), version=3),
    "half an entry": encode(_base()) + b"\x00" * 4,
    "unknown tag": encode([*_base(), (0x40, 0, 1)]),
    "tag 0": encode([*_base(), (0, 0, 1)]),
    "perm over 7": encode([(USER_OBJ, 8, UNDEFINED), (GROUP_OBJ, 4, UNDEFINED), (OTHER, 0, 0)]),
    "no USER_OBJ": encode([(GROUP_OBJ, 4, UNDEFINED), (OTHER, 0, UNDEFINED)]),
    "no GROUP_OBJ": encode([(USER_OBJ, 4, UNDEFINED), (OTHER, 0, UNDEFINED)]),
    "no OTHER": encode([(USER_OBJ, 4, UNDEFINED), (GROUP_OBJ, 0, UNDEFINED)]),
    "two USER_OBJ": encode([(USER_OBJ, 4, UNDEFINED), *_base()]),
    "two GROUP_OBJ": encode([*_base(), (GROUP_OBJ, 4, UNDEFINED)]),
    "two OTHER": encode([*_base(), (OTHER, 4, UNDEFINED)]),
    "two MASK": encode([*_base((USER, 4, 1001), mask=True), (MASK, 4, UNDEFINED)]),
    "USER without MASK": encode(_base((USER, 4, 1001))),
    "GROUP without MASK": encode(_base((GROUP, 4, 100))),
    "repeated USER id": encode(_base((USER, 4, 1001), (USER, 0, 1001), mask=True)),
    "repeated GROUP id": encode(_base((GROUP, 4, 100), (GROUP, 0, 100), mask=True)),
    "USER id 4294967295": encode(_base((USER, 4, UNDEFINED), mask=True)),
    "GROUP id 4294967295": encode(_base((GROUP, 4, UNDEFINED), mask=True)),
    "too long": encode(_base(*[(USER, 4, n) for n in range(8200)], mask=True)),
}


@pytest.mark.parametrize("value", REFUSED.values(), ids=REFUSED.keys())
def test_refused(value: bytes) -> None:
    assert acl_calc.parse(value) is None


def test_the_same_id_as_user_and_group_is_accepted() -> None:
    assert acl_calc.parse(encode(_base((USER, 4, 100), (GROUP, 4, 100), mask=True))) is not None


def test_the_entry_and_byte_bounds() -> None:
    most = encode(_base(*[(USER, 4, n) for n in range(8188)], mask=True))
    assert len(most) == 4 + 8 * 8192  # 8192 entries: over the bound
    assert acl_calc.parse(most) is None
    fits = encode(_base(*[(USER, 4, n) for n in range(8187)], mask=True))
    assert len(fits) == 4 + 8 * 8191 <= 65536
    assert acl_calc.parse(fits) is not None


def test_not_bytes_is_refused() -> None:
    assert acl_calc.parse(bytearray(VALID)) is None  # type: ignore[arg-type]
    assert acl_calc.parse(VALID.decode("latin-1")) is None  # type: ignore[arg-type]


def test_truncation_at_every_offset() -> None:
    assert acl_calc.parse(VALID) is not None
    for offset in range(len(VALID)):
        assert acl_calc.parse(VALID[:offset]) is None, offset


def _never_raises_and_round_trips(value: bytes) -> bool:
    parsed = acl_calc.parse(value)
    if parsed is None:
        return False
    assert encode(parsed.entries) == value
    return True


def test_random_bytes() -> None:
    rng = random.Random(SEED)
    parsed = 0
    for _ in range(10000):
        size = rng.choice([rng.randrange(0, 64), 4 + 8 * rng.randrange(0, 8)])
        value = bytes(rng.randrange(256) for _ in range(size))
        if rng.random() < 0.5 and size >= 4:  # mostly a valid header, to reach the entries
            value = struct.pack("<I", 2) + value[4:]
        parsed += _never_raises_and_round_trips(value)
    assert parsed < 10000


def test_random_entries_from_valid_parts() -> None:
    """Random sequences of well-formed entries: the parser accepts exactly those that obey the
    rules, decided here by an independent check."""
    rng = random.Random(SEED + 1)
    tags = [USER_OBJ, USER, GROUP_OBJ, GROUP, MASK, OTHER, 0x40]
    accepted = 0
    for _ in range(10000):
        entries = [
            (rng.choice(tags), rng.choice([0, 4, 7, 8]), rng.choice([1, 2, 3, UNDEFINED]))
            for _ in range(rng.randrange(0, 7))
        ]
        counts = {tag: sum(1 for t, _, _ in entries if t == tag) for tag in tags}
        users = [i for t, _, i in entries if t == USER]
        groups = [i for t, _, i in entries if t == GROUP]
        ok = (
            counts[0x40] == 0
            and all(p <= 7 for _, p, _ in entries)
            and counts[USER_OBJ] == counts[GROUP_OBJ] == counts[OTHER] == 1
            and counts[MASK] <= 1
            and (counts[MASK] == 1 or not users + groups)
            and len(set(users)) == len(users)
            and len(set(groups)) == len(groups)
            and UNDEFINED not in users + groups
        )
        assert _never_raises_and_round_trips(encode(entries)) == ok
        accepted += ok
    assert accepted > 10  # both outcomes are exercised


def test_every_permutation_of_a_valid_value_parses_the_same() -> None:
    entries = [
        (USER_OBJ, 6, UNDEFINED),
        (USER, 4, 1001),
        (GROUP_OBJ, 4, UNDEFINED),
        (MASK, 4, UNDEFINED),
        (OTHER, 0, UNDEFINED),
    ]
    for order in itertools.permutations(entries):
        parsed = acl_calc.parse(encode(order))
        assert parsed is not None
        assert parsed.users == ((1001, 4),)
        assert parsed.mask == 4
