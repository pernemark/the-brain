"""The NT descriptor parser (``docs/work/M04-20.md`` criterion 7, decision 10; pure)."""

from __future__ import annotations

import itertools
import random
import struct

import pytest

from brain.connectors.files import sd_calc
from tests.connectors.files import nt_encode as nt
from tests.connectors.files.nt_encode import allow, deny

OWNER = nt.user(1000)
GROUP = nt.user(513)
FLAG_SETS = (0x00, 0x01, 0x02, 0x03, 0x04, 0x08, 0x0B, 0x10, 0x1F)


def _good(control: int = nt.SELF_RELATIVE | nt.DACL_PRESENT) -> bytes:
    return nt.descriptor(OWNER, GROUP, [allow(nt.EVERYONE, 1)], control=control)


@pytest.mark.parametrize(("kind", "flags"), list(itertools.product((nt.ALLOW, nt.DENY), FLAG_SETS)))
def test_one_ace_of_each_kind_and_flags(kind: int, flags: int) -> None:
    data = nt.descriptor(OWNER, GROUP, [nt.Ace(kind, flags, 0x001200A9, nt.unix_group(20001))])
    parsed = sd_calc.parse(data)
    assert parsed == sd_calc.Descriptor(
        OWNER, GROUP, (sd_calc.Ace(kind, flags, 0x001200A9, "S-1-22-2-20001"),)
    )


def test_many_aces_in_order_and_both_acl_revisions() -> None:
    aces = [
        deny(nt.user(1001), 0x20),
        allow(nt.EVERYONE, 0x1),
        allow("S-1-5-32-544", 0x1F01FF, 0x13),
        allow("S-1-0-0", 0),
    ]
    for revision in (2, 4):
        parsed = sd_calc.parse(nt.descriptor(OWNER, GROUP, aces, revision=revision))
        assert parsed is not None
        assert [(a.type, a.flags, a.mask, a.sid) for a in parsed.dacl] == [
            (a.type, a.flags, a.mask, a.sid) for a in aces
        ]


def test_an_empty_dacl_parses_and_grants_nobody() -> None:
    parsed = sd_calc.parse(nt.descriptor(OWNER, GROUP, []))
    assert parsed is not None
    assert parsed.dacl == ()


def test_other_control_bits_are_accepted() -> None:
    # SE_DACL_AUTO_INHERITED and SE_DACL_PROTECTED, as servers return them.
    data = _good(control=nt.SELF_RELATIVE | nt.DACL_PRESENT | 0x0400 | 0x1000)
    assert sd_calc.parse(data) is not None


def _with(data: bytes, offset: int, fmt: str, value: int) -> bytes:
    buffer = bytearray(data)
    struct.pack_into(fmt, buffer, offset, value)
    return bytes(buffer)


GOOD = _good()
DACL_AT = 20
ACE_AT = DACL_AT + 8


def _refusals() -> dict[str, object]:
    big = [allow(nt.EVERYONE, 1)] * 1821
    owner_only = nt.descriptor(OWNER, None, [allow(nt.EVERYONE, 1)])
    group_only = nt.descriptor(None, GROUP, [allow(nt.EVERYONE, 1)])
    return {
        "not bytes": bytearray(GOOD),
        "a str": "S-1-1-0",
        "None": None,
        "too short": GOOD[:19],
        "over 65536 bytes": GOOD + b"\x00" * (65537 - len(GOOD)),
        "revision 2": _with(GOOD, 0, "<B", 2),
        "not self-relative": _with(GOOD, 2, "<H", nt.DACL_PRESENT),
        "DACL not present": _with(GOOD, 2, "<H", nt.SELF_RELATIVE),
        "NULL DACL": nt.descriptor(OWNER, GROUP, None),
        "no owner": group_only,
        "no group": owner_only,
        "owner offset unaligned": _with(GOOD, 4, "<I", 22),
        "owner offset past the end": _with(GOOD, 4, "<I", len(GOOD)),
        "owner offset inside the header": _with(GOOD, 4, "<I", 4),
        "group offset past the end": _with(GOOD, 8, "<I", len(GOOD) + 4),
        "DACL offset unaligned": _with(GOOD, 16, "<I", 22),
        "DACL offset past the end": _with(GOOD, 16, "<I", 4096),
        "SACL offset unaligned": _with(GOOD, 12, "<I", 21),
        "SACL offset past the end": _with(GOOD, 12, "<I", 4096),
        "ACL revision 3": nt.descriptor(OWNER, GROUP, [allow(nt.EVERYONE, 1)], revision=3),
        "ACL revision 1": nt.descriptor(OWNER, GROUP, [allow(nt.EVERYONE, 1)], revision=1),
        "AclSize past the buffer": _with(GOOD, DACL_AT + 2, "<H", 4096),
        "AclSize under its header": _with(GOOD, DACL_AT + 2, "<H", 4),
        "AceCount over the entries": _with(GOOD, DACL_AT + 4, "<H", 2),
        "1821 entries": nt.descriptor(OWNER, GROUP, big),
        "ACE size 12": _with(GOOD, ACE_AT + 2, "<H", 12),
        "ACE size not a multiple of 4": _with(GOOD, ACE_AT + 2, "<H", 22),
        "ACE size past the ACL": _with(GOOD, ACE_AT + 2, "<H", 24),
        "AclSize inside its last ACE": _with(GOOD, DACL_AT + 2, "<H", 8 + 16),
        "ACE size larger than its SID": _with(
            nt.descriptor(OWNER, GROUP, [allow(nt.EVERYONE, 1), allow(nt.EVERYONE, 1)]),
            ACE_AT + 2,
            "<H",
            24,
        ),
        "object ACE": _with(GOOD, ACE_AT, "<B", 0x05),
        "callback ACE": _with(GOOD, ACE_AT, "<B", 0x09),
        "audit ACE": _with(GOOD, ACE_AT, "<B", 0x02),
        "mandatory label ACE": _with(GOOD, ACE_AT, "<B", 0x11),
        "resource attribute ACE": _with(GOOD, ACE_AT, "<B", 0x12),
        "conditional callback ACE": _with(GOOD, ACE_AT, "<B", 0x0B),
        "flag SUCCESSFUL_ACCESS": _with(GOOD, ACE_AT + 1, "<B", 0x40),
        "flag FAILED_ACCESS": _with(GOOD, ACE_AT + 1, "<B", 0x80),
        "flag 0x20": _with(GOOD, ACE_AT + 1, "<B", 0x20),
        "ACE SID revision 2": _with(GOOD, ACE_AT + 8, "<B", 2),
        "owner SID revision 0": _owner_rev(GOOD, 0),
        "16 sub-authorities": nt.descriptor(OWNER, GROUP, [allow("S-1-5" + "-1" * 16, 1)]),
        "authority 2**32": nt.descriptor(OWNER, GROUP, [allow(f"S-1-{2**32}-1", 1)]),
        "owner authority 2**40": nt.descriptor(f"S-1-{2**40}-1", GROUP, []),
    }


def _owner_rev(data: bytes, revision: int) -> bytes:
    (owner_at,) = struct.unpack_from("<I", data, 4)
    return _with(data, owner_at, "<B", revision)


REFUSALS = _refusals()


@pytest.mark.parametrize("data", REFUSALS.values(), ids=REFUSALS.keys())
def test_refused(data: object) -> None:
    assert sd_calc.parse(data) is None


def test_the_refusal_fixtures_differ_from_a_good_one_only_where_named() -> None:
    assert sd_calc.parse(GOOD) is not None
    assert sd_calc.parse(nt.descriptor(OWNER, GROUP, [allow(nt.EVERYONE, 1)] * 1820)) is not None
    assert sd_calc.parse(nt.descriptor(OWNER, GROUP, [allow("S-1-5" + "-1" * 15, 1)])) is not None
    assert sd_calc.parse(nt.descriptor(OWNER, GROUP, [allow(f"S-1-{2**32 - 1}-1", 1)])) is not None
    assert sd_calc.parse(GOOD + b"\x00" * (65536 - len(GOOD))) is not None


@pytest.mark.parametrize(
    "aces",
    [
        [],
        [allow(nt.EVERYONE, 1)],
        [deny(nt.user(1001), 0x20, 0x0B), allow(nt.NETWORK, 0x1F01FF, 0x10)],
    ],
    ids=["empty", "one", "two"],
)
def test_truncated_at_every_offset(aces: list[nt.Ace]) -> None:
    data = nt.descriptor(OWNER, GROUP, aces)
    assert sd_calc.parse(data) is not None
    for end in range(len(data)):
        assert sd_calc.parse(data[:end]) is None, end


def _encode_back(data: bytes, parsed: sd_calc.Descriptor) -> bytes:
    """The test-side encoding of what the parser read, with the header's own control and the
    ACL's own revision."""
    (control,) = struct.unpack_from("<H", data, 2)
    (dacl_at,) = struct.unpack_from("<I", data, 16)
    aces = [nt.Ace(a.type, a.flags, a.mask, a.sid) for a in parsed.dacl]
    return nt.descriptor(parsed.owner, parsed.group, aces, control=control, revision=data[dacl_at])


def test_random_bytes_never_raise_and_parse_only_when_they_encode_back() -> None:
    rng = random.Random(20261222)
    parsed_count = 0
    for _ in range(10_000):
        data = rng.randbytes(rng.randrange(0, 200))
        parsed = sd_calc.parse(data)
        if parsed is not None:
            parsed_count += 1
            assert _encode_back(data, parsed) == data
    assert parsed_count == 0  # random bytes are, in practice, never a valid descriptor


def test_mutated_descriptors_never_raise_and_hold_only_valid_entries() -> None:
    rng = random.Random(4)
    base = nt.descriptor(
        OWNER, GROUP, [deny(nt.user(1001), 0x20, 0x0B), allow(nt.EVERYONE, 0x1, 0x10)]
    )
    seen = 0
    for _ in range(10_000):
        buffer = bytearray(base)
        for _ in range(rng.randrange(1, 4)):
            buffer[rng.randrange(len(buffer))] = rng.randrange(256)
        parsed = sd_calc.parse(bytes(buffer))
        if parsed is None:
            continue
        seen += 1
        assert sd_calc.sid_ok(parsed.owner)
        assert sd_calc.sid_ok(parsed.group)
        for entry in parsed.dacl:
            assert entry.type in (sd_calc.ALLOW, sd_calc.DENY)
            assert entry.flags & ~sd_calc.KNOWN_FLAGS == 0
            assert sd_calc.sid_ok(entry.sid)
    assert seen  # some mutations (in a mask, say) still parse


SIDS_OK = ["S-1-1-0", "S-1-5-2", "S-1-5-21-1-2-3-1001", "S-1-0-0", f"S-1-{2**32 - 1}-1", "S-1-5"]
SIDS_REFUSED: dict[str, object] = {
    "lower case": "s-1-1-0",
    "leading zero": "S-1-01-0",
    "leading zero sub": "S-1-5-021",
    "revision 2": "S-2-1-0",
    "authority 2**32": f"S-1-{2**32}-1",
    "sub 2**32": f"S-1-5-{2**32}",
    "hex authority": "S-1-0x5-1",
    "16 subs": "S-1-5" + "-1" * 16,
    "empty": "",
    "trailing dash": "S-1-5-",
    "space": "S-1-5 -1",
    "not text": 1,
    "bytes": b"S-1-1-0",
}


@pytest.mark.parametrize("text", SIDS_OK)
def test_canonical_sid_text(text: str) -> None:
    assert sd_calc.sid_ok(text)


@pytest.mark.parametrize("text", SIDS_REFUSED.values(), ids=SIDS_REFUSED.keys())
def test_refused_sid_text(text: object) -> None:
    assert not sd_calc.sid_ok(text)


def test_parsed_sid_text_is_canonical() -> None:
    parsed = sd_calc.parse(
        nt.descriptor("S-1-5-21-0-7-1000", "S-1-0-0", [allow("S-1-5-32-544", 1)])
    )
    assert parsed is not None
    assert (parsed.owner, parsed.group, parsed.dacl[0].sid) == (
        "S-1-5-21-0-7-1000",
        "S-1-0-0",
        "S-1-5-32-544",
    )
