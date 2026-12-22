"""Revisions, ids and re-hashing (pure; ``docs/work/M04-6.md`` criterion 10, decisions 1 and 5;
``docs/work/M04-8.md`` decision 2: the ancestor-``ctime`` candidate rule is dropped). The change
keys are ``test_key_calc.py``."""

from __future__ import annotations

import hashlib

import pytest

from brain.connectors.files import scan_calc
from brain.connectors.files.backend import Entry
from brain.core.connector_api import KnownItem

SHA = "sha256:" + "0" * 64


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


def _known(revision: str | None = SHA, deleted: bool = False) -> KnownItem:
    return KnownItem("fid:7", "f", deleted, revision, None)


def test_when_a_file_is_read_again() -> None:
    entry = _entry(mtime_ns=100, ctime_ns=200)
    assert scan_calc.needs_hash(None, entry, _known())  # a full pass
    assert scan_calc.needs_hash(300, entry, None)  # unknown
    assert scan_calc.needs_hash(300, entry, _known(deleted=True))
    assert scan_calc.needs_hash(300, entry, _known(None))
    assert scan_calc.needs_hash(300, entry, _known("meta:4:100:200"))
    assert scan_calc.needs_hash(200, entry, _known())  # ctime at since
    assert scan_calc.needs_hash(100, _entry(mtime_ns=100, ctime_ns=50), _known())
    assert not scan_calc.needs_hash(201, entry, _known())
    assert "ancestor" not in str(scan_calc.needs_hash.__code__.co_varnames)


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
