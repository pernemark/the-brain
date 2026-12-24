"""The cache changes nothing but the cost (``docs/work/M04-25.md`` criterion 2): over generated
trees (fixed seeds) the changes, their keys, the deletions and the evidence of a pass are those of
one with the cache switched off, for the first pass, an unchanged one and one after random changes,
with and without a directory the platform may not list. Descriptors written over SMB; synthetic
SIDs only.
"""

from __future__ import annotations

import os
import random
import uuid
from collections.abc import Iterator

import pytest

from brain.connectors.files import groups, smb_backend, walk_phase
from brain.core.connector_api import Change, Checkpoint, Source
from tests.connectors.files import nt_encode, smb_support, support
from tests.connectors.files.group_seam import Evidence, without_cache
from tests.connectors.files.nt_encode import EVERYONE, allow, deny
from tests.connectors.files.smb_nt import (
    FILE_READ,
    GROUP,
    OTHER_GROUP,
    TRAVERSE,
    NtArea,
    nt_area,
)

pytestmark = pytest.mark.anyio
FILES, DIRECTORIES = 14, 9
Found = tuple[list[Change], dict[str, frozenset[str] | None]]


@pytest.fixture
def area() -> Iterator[NtArea]:
    with nt_area(smb_support.stand_in(), f"r-{uuid.uuid4().hex[:12]}") as made:
        yield made


class Tree:
    """A generated tree: directories at depth 1 to 4 and files at depth 0 to 4."""

    def __init__(self, area: NtArea, seed: int, closed: bool) -> None:
        self.area = area
        self.random = random.Random(seed)
        self.count = 0
        self.directories = [""]
        self.files: list[str] = []
        for _ in range(DIRECTORIES):
            above = [d for d in self.directories if d.count("/") < 3]
            self.directories.append(self._new(self.random.choice(above), "d"))
            area.directory(self.directories[-1])
        for _ in range(FILES):
            self.add()
        for directory in self.directories[1:]:
            self.grant(directory)
        if closed:  # its descriptor lets nobody list or traverse it, the platform included
            area.directory("closed")
            area.file("closed/inside")
            area.writer.set_dacl("closed", [])

    def _new(self, directory: str, kind: str) -> str:
        self.count += 1
        return f"{directory}/{kind}{self.count}".lstrip("/")

    def add(self) -> None:
        path = self._new(self.random.choice(self.directories), "f")
        self.area.file(path)
        self.files.append(path)
        self.grant(path)

    def grant(self, path: str) -> None:
        """Wide, narrow for one of two groups, a deny entry, or an entry of an unknown kind."""
        mask = FILE_READ if path in self.files else TRAVERSE
        more: list[nt_encode.Ace] = []
        kind = self.random.choice(["wide", "wide", "narrow", "other", "deny", "unknown"])
        if kind == "deny":
            more = [deny(GROUP, mask)]
        elif kind == "unknown":
            more = [allow(OTHER_GROUP, 0x1000_0000)]  # a generic bit in an entry
        sids = {"narrow": GROUP, "other": OTHER_GROUP}
        self.area.grant(path, sids.get(kind, EVERYONE), more=more)

    def change(self) -> None:
        """Files made, moved, rewritten, deleted and granted anew, directories too."""
        root = self.area.root
        deleted = [self.files.pop(self.random.randrange(len(self.files))) for _ in range(3)]
        for _ in range(3):
            self.add()
            moved = self.files.pop(self.random.randrange(len(self.files)))
            target = self._new(self.random.choice(self.directories), "f")
            os.rename(root / moved, root / target)
            self.files.append(target)
            self.area.writer.file(self.random.choice(self.files), b"rewritten synthetic")
            self.grant(self.random.choice(self.files))
        for directory in self.random.sample(self.directories[1:], 3):
            self.grant(directory)
        for path in deleted:  # after the last file was made, so none takes its id
            os.unlink(root / path)
        old = self.random.choice(self.directories[1:])
        new = f"{old}-renamed"
        os.rename(root / old, root / new)

        def after(path: str) -> str:
            return new + path[len(old) :] if (path + "/").startswith(old + "/") else path

        self.files = [after(path) for path in self.files]
        self.directories = [after(path) for path in self.directories]


async def _pass(
    src: Source, checkpoint: Checkpoint | None, evidence: Evidence
) -> tuple[Found, Checkpoint]:
    evidence.take()
    found, _, after = await support.full_pass(src, checkpoint, guard=False)
    return (found, evidence.take()), after


@pytest.mark.parametrize(
    ("seed", "closed", "page_size"),
    [(1, False, 100), (2, True, 100), (3, False, 7), (8, True, 7), (6, False, 1)],
)
async def test_a_pass_with_the_cache_gives_what_one_without_gives(
    area: NtArea, monkeypatch: pytest.MonkeyPatch, seed: int, closed: bool, page_size: int
) -> None:
    """``closed``: a directory the platform may not list, so the pass is incomplete and its sweep
    reads every known file again."""
    monkeypatch.setattr(smb_backend, "CLOCK_MARGIN_NS", 0)
    monkeypatch.setattr(walk_phase, "LOOKUP_CHUNK", 8)
    monkeypatch.setattr(groups, "SIZE", 5)
    evidence = Evidence(monkeypatch)
    tree = Tree(area, seed, closed)
    cached, plain = (
        smb_support.smb_source(area.stand, area.name, page_size=page_size) for _ in range(2)
    )
    ends: list[Checkpoint | None] = [None, None]
    seen: list[Found] = []
    for step in range(3):
        if step == 2:
            tree.change()
        support.settle()
        with_cache, ends[0] = await _pass(cached, ends[0], evidence)
        with monkeypatch.context() as patch:
            without_cache(patch)
            without, ends[1] = await _pass(plain, ends[1], evidence)
        assert with_cache == without
        seen.append(with_cache)
    first, unchanged, changed = seen
    assert {change.kind for change in first[0]} == {"added"}
    assert len(first[0]) == FILES
    assert None in first[1].values()
    assert len(set(first[1].values())) > 2
    assert unchanged[0] == []
    assert {"added", "changed", "renamed", "deleted"} == {change.kind for change in changed[0]}
