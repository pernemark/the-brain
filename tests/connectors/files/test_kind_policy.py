"""When a live file is unchanged (``docs/work/M04-26.md`` decisions 1 to 3 and the amendment's
point 6): its state is the known key's and the catalog holds no grant other than what was read.
"""

from __future__ import annotations

import pytest

from brain.connectors.files import key_calc, kind_policy
from brain.core.connector_api import Change, KnownItem, evidence_digest

STATE, OTHER_STATE = "a" * 64, "b" * 64
KEY = key_calc.change_key(STATE, None)
NARROW = frozenset({"fs:uid/share.test/1"})
WIDE = NARROW | {"fs:other/share.test"}
NOBODY: frozenset[str] = frozenset()


def _known(held: frozenset[str] | None, path: str = "f", deleted: bool = False) -> KnownItem:
    digest = None if held is None else evidence_digest(held)
    return KnownItem("fid:1", path, deleted, "sha256:" + "0" * 64, KEY, digest)


@pytest.mark.parametrize(
    ("held", "read", "reported"),
    [
        (NARROW, NARROW, False),
        (WIDE, NARROW, True),
        (NARROW, WIDE, True),
        (WIDE, None, True),
        (WIDE, NOBODY, True),
        (None, NARROW, False),
        (None, None, False),
        (None, NOBODY, False),
    ],
)
def test_a_live_file_in_its_known_state(
    held: frozenset[str] | None, read: frozenset[str] | None, reported: bool
) -> None:
    known = _known(held)
    assert kind_policy.grants_other(known, read) is reported
    expected = ("changed", KEY) if reported else None
    assert kind_policy.decide(None, "f", STATE, read, known) == expected
    moved = ("renamed", KEY) if reported else None
    assert kind_policy.decide(None, "g", STATE, read, known) == moved


@pytest.mark.parametrize("held", [None, NARROW])
def test_what_does_not_ask_the_catalogs_grant(held: frozenset[str] | None) -> None:
    known = _known(held)
    assert kind_policy.decide(None, "f", OTHER_STATE, NARROW, known) == ("changed", KEY)
    assert kind_policy.decide(None, "f", STATE, None, known, unread=True) == ("changed", KEY)
    assert kind_policy.decide(None, "f", STATE, NARROW, None) == ("added", None)
    assert kind_policy.decide(None, "f", STATE, NARROW, _known(None, deleted=True)) == (
        "added",
        KEY,
    )
    earlier = Change("changed", "fid:1", "fs2:earlier", "f", "sha256:" + "0" * 64, "f", "share")
    assert kind_policy.decide(earlier, "f", STATE, NARROW, known) == ("changed", "fs2:earlier")
