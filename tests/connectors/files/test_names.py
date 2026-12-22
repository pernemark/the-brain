"""Names, paths and the reversible escape (``docs/work/M04-6.md`` criterion 6, decision 8;
``docs/work/README.md`` "Connector items" rules 1, 11, 16 and 18)."""

from __future__ import annotations

import os
import random
from pathlib import Path

import pytest

from brain.connectors.files import fetching, local_backend, names_policy
from brain.connectors.files.backend import FileRead
from brain.connectors.files.errors import ItemUnavailable
from brain.core.connector_api import ItemRef
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id, write

pytestmark = pytest.mark.anyio

RULE_16 = [
    "\u3033",
    "\u2cc6",
    "\u1735",
    "\u0337",
    "\u0338",
    "\u20e5",
    "\u2afb",
    "\u2afd",
    "\u29f5",
    "\u29f9",
    "\u0701",
    "\ua4f8",
    "\u00b7",
    "\u2e2e",
    "\u00a5",
    "\u20a9",
]
SLASHES = list("\\\u2215\u2044\u29f8\uff0f\ufe68\uff3c\u2216\u2571\u27cb\u2f03")
SPECIAL = [
    "\u00a0",
    "\u3000",
    "\u2028",
    "\u200d",
    "\u200c",
    "\ufe0f",
    "\U000e0100",
    "\u2100",
    "\uff1a",
    "\uff21",
    ".",
    "..",
    "...",
    ". ",
    " ",
    "   ",
    "\u0301",
    "e\u0301",
    "\u1100\u1161",
    "\u3002",
    "\uff61",
    "\uff0e",
    "%",
    "%25",
    "%u0041",
    "C:x",
    "CON",
    "b:ads",
    "x.",
    "x ",
]
CORPUS = (
    [chr(code) for code in range(0x100)]
    + [chr(code) for code in range(0xD800, 0xE000)]
    + RULE_16
    + SLASHES
    + SPECIAL
)
ALPHABET = sorted({char for name in CORPUS for char in name} | set("aZ09_-"))


def _random_names() -> list[str]:
    rng = random.Random(46)
    return ["".join(rng.choice(ALPHABET) for _ in range(rng.randint(1, 12))) for _ in range(10_000)]


def test_round_trip_injectivity_and_contract() -> None:
    names = CORPUS + _random_names()
    seen: dict[str, str] = {}
    for name in names:
        segment = names_policy.encode(name)
        assert names_policy.decode(segment) == name
        assert seen.setdefault(segment, name) == name, "two names gave one segment"
        ItemRef("x", segment)  # passes the contract's path rule
    assert len(seen) == len(set(names))


@pytest.mark.parametrize("segment", ["%u0041", "%2e", "%", "%Z1", "%D800", "%U000041", "%2", ""])
def test_decode_refuses_what_encode_never_gives(segment: str) -> None:
    assert names_policy.decode(segment) is None


def test_examples_of_both_tiers() -> None:
    assert names_policy.encode("report.txt") == "report.txt"
    assert names_policy.encode("50% off") == "50%25 off"
    assert names_policy.encode("%u0041") == "%25u0041"
    assert names_policy.encode("..") == "%2E%2E"
    assert names_policy.encode("C:x") == "C%3Ax"
    assert names_policy.encode("\udcff\udcfe.txt") == "%uDCFF%uDCFE%2Etxt"
    assert names_policy.encode("a\U0001f600\x00") == "a%U01F600%00"


FS_NAMES = [
    *RULE_16,
    "a/C:x",
    "\u0391:x",
    "CON",
    "NUL",
    "COM1",
    "CON.txt",
    "a/b:ads",
    "x.",
    "x..",
    "x ",
]


async def test_rule_16_names_on_the_real_filesystem(root: Path, recorder: OsRecorder) -> None:
    contents = {}
    for index, name in enumerate(FS_NAMES):
        contents[name] = f"synthetic {index}".encode()
        write(root, name, contents[name])
    src = support.source(root)
    result = await support.discover(src)
    by_id = {i.ref.external_id: i for i in result.items}
    root_dev = os.stat(root).st_dev
    for name in FS_NAMES:
        status = os.lstat(root / name)
        item = by_id[file_id(root / name)]
        assert item.status == "available"
        segments = [names_policy.encode(part) for part in name.split("/")]
        assert item.ref.path == "/".join(segments)
        fetched = await support.fetch(src, item.ref)
        assert fetched.content == contents[name]
        assert status.st_dev == root_dev
    assert len(result.items) == len(FS_NAMES)
    assert recorder.violations == []


async def test_a_name_that_is_not_utf8(root: Path) -> None:
    raw = os.fsencode(root) + b"/\xff\xfe.txt"
    with open(raw, "wb") as handle:
        handle.write(b"not utf-8 name")
    src = support.source(root)
    (item,) = (await support.discover(src)).items
    assert item.ref.path == "%uDCFF%uDCFE%2Etxt"
    fetched = await support.fetch(src, item.ref)
    assert fetched.content == b"not utf-8 name"
    assert fetched.title == "\ufffd\ufffd.txt"


async def test_nfc_and_nfd_siblings_are_two_items(root: Path) -> None:
    write(root, "\u00e9.txt", b"composed")
    write(root, "e\u0301.txt", b"decomposed")
    src = support.source(root)
    result = await support.discover(src)
    assert len({i.ref.path for i in result.items}) == 2
    contents = {(await support.fetch(src, i.ref)).content for i in result.items}
    assert contents == {b"composed", b"decomposed"}


async def test_a_case_rename_between_changes_and_fetch(root: Path) -> None:
    write(root, "A.txt", b"upper")
    src = support.source(root)
    (change,) = (await support.changes(src, None)).changes
    os.rename(root / "A.txt", root / "a.txt")
    with pytest.raises(ItemUnavailable):
        await support.fetch(src, change.ref)


NON_CANONICAL = ["%u0041", "%2e", "a/%", "a/%u0041", "%41", "x%2Fy", "%u00e9", "%u00E9"]


@pytest.mark.parametrize("path", NON_CANONICAL)
async def test_fetch_refuses_a_non_canonical_path_before_any_call(
    root: Path, recorder: OsRecorder, path: str
) -> None:
    with pytest.raises(ItemUnavailable):
        await support.fetch(support.source(root), ItemRef("fid:1", path), guard=False)
    # nothing but opening the root, one component at a time, and the mount check of the root
    # (M04-10 decision 3: the root is its own covering root, so one fdinfo): no name of the ref
    # is looked up
    opening_root = [("open", "/")] + [("open", os.fsencode(p)) for p in str(root).split("/")[1:]]
    mount_check = [path for kind, path, _ in recorder.events if kind == "mount"]
    assert len(mount_check) == 1
    assert [call for call in recorder.calls if call[1] not in mount_check] == opening_root
    assert recorder.violations == []


# Canonical escapes (they round-trip) of names no directory listing ever holds.
UNLISTABLE = ["%2E", "%2E%2E", "%2E%2E%2Fx", "x%2Fy", "a/%2E%2E%2Fa", "a%00b", "a/%2E%2E"]


@pytest.mark.parametrize("path", UNLISTABLE)
async def test_fetch_refuses_an_unlistable_name_before_the_backend(
    root: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """The escape decodes these back to ``.``, ``..`` or a name with ``/`` or NUL; ``raw_names``
    refuses them, so the backend's own one-component rule is never the only guard."""
    for segment in path.split("/"):
        assert names_policy.decode(segment) is not None
    assert fetching.raw_names(ItemRef("fid:1", path)) is None
    reads: list[tuple[str, ...]] = []

    async def spy(self: object, names: tuple[str, ...], file_id: int, limit: int) -> FileRead:
        reads.append(names)
        raise AssertionError("read_file reached")

    monkeypatch.setattr(local_backend.LocalBackend, "read_file", spy)
    with pytest.raises(ItemUnavailable):
        await support.fetch(support.source(root), ItemRef("fid:1", path), guard=False)
    assert reads == []


def test_raw_names_keeps_a_listable_name() -> None:
    names = ("a", "..x", "%", "a\\b")
    segments = tuple(names_policy.encode(name) for name in names)
    parsed = fetching.raw_names(ItemRef("fid:7", "/".join(segments)))
    assert parsed == (segments, names, 7)
