"""Revisions, change keys and candidates (pure; ``docs/work/M04-6.md`` criterion 10, decisions 1,
5, 6 and 7)."""

from __future__ import annotations

import hashlib

import pytest

from brain.connectors.files import scan_calc
from brain.connectors.files.backend import Entry


def _entry(**changes: object) -> Entry:
    fields: dict[str, object] = {
        "name": "f",
        "kind": "file",
        "file_id": 7,
        "size": 4,
        "mtime_ns": 100,
        "ctime_ns": 200,
        "links": 1,
        "same_volume": True,
    }
    fields.update(changes)
    return Entry(**fields)  # type: ignore[arg-type]


def test_two_writes_in_one_tick_give_two_revisions() -> None:
    """Equal size and (patched) equal times: the revision is of the bytes, never of the times."""
    first, second = b"abcd", b"wxyz"
    assert scan_calc.sha256_revision(first) != scan_calc.sha256_revision(second)
    assert scan_calc.sha256_revision(first) == "sha256:" + hashlib.sha256(first).hexdigest()
    entry = _entry()
    assert scan_calc.meta_revision(entry) == "meta:4:100:200"


def test_change_keys() -> None:
    base = ("fid:7", "a/b", "sha256:" + "0" * 64, 200)
    key = scan_calc.change_key(*base)
    assert key == scan_calc.change_key(*base)
    assert key is not None
    assert key.startswith("fs1:")
    assert len(key) == 4 + 64
    for index, other in enumerate(("fid:8", "a/c", "sha256:" + "1" * 64, 201)):
        changed = list(base)
        changed[index] = other
        assert scan_calc.change_key(*changed) != key  # type: ignore[arg-type]


def test_the_kind_is_not_part_of_the_key() -> None:
    assert "kind" not in scan_calc.change_key.__code__.co_varnames


def test_length_prefixes_keep_fields_apart() -> None:
    assert scan_calc.change_key("a:b", "c", "r", 1) != scan_calc.change_key("a", "b:c", "r", 1)
    assert scan_calc.change_key("ab", "c", "r", 1) != scan_calc.change_key("a", "bc", "r", 1)


def test_no_key_is_a_core_replacement_key() -> None:
    key = scan_calc.change_key("refused:", "x", "y", 0)
    assert key is not None
    assert not key.startswith("refused:")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("fid:0", 0), ("fid:12", 12), (f"fid:{2**64 - 1}", 2**64 - 1)],
)
def test_external_ids(value: str, expected: int) -> None:
    assert scan_calc.file_id_of(value) == expected
    assert scan_calc.external_id(expected) == value


@pytest.mark.parametrize(
    "value", ["fid:007", "fid:", "fid:-1", "fid:1 ", "fid:\u0661", f"fid:{2**64}", "x:1", 1]
)
def test_external_ids_it_never_wrote(value: object) -> None:
    assert scan_calc.file_id_of(value) is None


def test_candidates() -> None:
    entry = _entry(mtime_ns=100, ctime_ns=200)
    assert scan_calc.is_candidate(None, entry, ())
    assert scan_calc.is_candidate(200, entry, ())  # at since
    assert not scan_calc.is_candidate(201, entry, ())
    assert scan_calc.is_candidate(100, _entry(mtime_ns=100, ctime_ns=50), ())
    assert scan_calc.is_candidate(300, entry, (10, 300))  # an ancestor directory moved
    assert not scan_calc.is_candidate(300, entry, (10, 299))


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({}, None),
        ({"links": 2}, "hard_link"),
        ({"kind": "symlink"}, "symlink"),
        ({"kind": "special"}, "special_file"),
        ({"same_volume": False}, "other_filesystem"),
    ],
)
def test_file_reasons(changes: dict[str, object], reason: str | None) -> None:
    assert scan_calc.file_reason(_entry(**changes)) == reason
