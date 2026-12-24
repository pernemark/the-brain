"""What a pass, ``discover`` and ``permissions`` cost on both backends (``docs/work/M04-20.md``
criterion 12, decision 15): 200 files at depth 3 (2 x 2 x 5 directories of 10 files), every file
known.

``pytest -s tests/connectors/files/test_cost.py`` prints the requests (SMB) or system calls
(local) per file for the walk, the sweep and ``permissions``, and the wall time of the pass.
Nothing is asserted about time. The SMB requests are bounded by a formula in ``D``, the number of
directories from the share root to the file's own directory (the ``share_path`` directory
included; here 5), so a full re-listing for each file turns the test red:

- a checked directory open and close is 5 requests (``CREATE``, name, volume, id, ``CLOSE``), a
  checked file open 6 (its links as well), and a node's facts 3 more (basic information, the
  descriptor, basic information);
- ``access`` alone, as ``permissions`` makes it: every directory with its facts, the file with its
  facts, and every directory again: ``8 D + 9 + 5 D``;
- in a group (``docs/work/M04-25.md``) each of its ``G`` directories is read with its facts and
  confirmed the same way: ``16 G`` for the walk, and less for the sweep, which needs no
  descriptor;
- the walk, per file: the file's part of ``access`` (9) and its own open in the listing (6); and
  the listings: at most ``10 D + 9`` a directory;
- the sweep, per file: one filtered listing and the file's open (at most ``15``);
- ``discover``, per file (``docs/work/M12-71.md``): three checked opens of the file with its times
  and size, and its content (24), and its own open in the listing (6); the listings; and each
  directory of a group once more and confirmed, as for the walk (without its descriptor, so
  ``12 G``);
- each call opens its own connection and checks the root: at most ``ROOT_COST`` requests a page.

The whole tree is one group of the walk, of ``discover`` and of the sweep (227 visits, 200 known
items).

The clock margin (a file written within it is read again by the next pass, so its content is not
trusted to a coarse timestamp) is set to 0, so the pass measured is one over an unchanged share.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, local_backend, smb_backend, sweep
from brain.core.connector_api import ItemRef, Source
from tests.connectors.files import smb_support, support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.smb_support import HostWriter

pytestmark = pytest.mark.anyio
FILES, LEAVES, DIRECTORIES = 200, 20, 1 + 2 + 4 + 20
DEPTH = 5  # D: the share root, share_path, and three directories
LISTING = 10 * DEPTH + 9
ACCESS = 13 * DEPTH + 9
ROOT_COST = 80
PER_FILE = 15
READ_FILE = 24
OPEN_IN_LISTING = 6
GROUP = 16 * (1 + DIRECTORIES)  # every directory of the tree and the share root


@pytest.fixture(autouse=True)
def _no_margin(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (local_backend, smb_backend):
        monkeypatch.setattr(module, "CLOCK_MARGIN_NS", 0)


def _tree(root: Path) -> None:
    writer = HostWriter(root)
    for a in range(2):
        writer.directory(f"a{a}")
        for b in range(2):
            writer.directory(f"a{a}/b{b}")
            for c in range(5):
                writer.directory(f"a{a}/b{b}/c{c}")
                for n in range(10):
                    writer.file(f"a{a}/b{b}/c{c}/f{n}", b"synthetic")
    support.settle()


class Measured:
    def __init__(self, count: Callable[[], int], monkeypatch: pytest.MonkeyPatch) -> None:
        self.count = count
        self.sweep = 0
        self.sweep_pages = 0
        page = sweep.sweep_page

        async def counted(*args: Any) -> Any:
            before = self.count()
            try:
                return await page(*args)
            finally:
                self.sweep += self.count() - before
                self.sweep_pages += 1

        monkeypatch.setattr(sweep, "sweep_page", counted)

    async def run(self, src: Source, label: str) -> tuple[int, int, int, int]:
        """(walk, sweep, permissions, pages) of a pass in which every file is known."""
        first, _, checkpoint = await support.full_pass(src, guard=False)
        assert len(first) == FILES
        self.sweep = self.sweep_pages = 0
        before, started = self.count(), time.perf_counter()
        found, starts, _ = await support.full_pass(src, checkpoint, guard=False)
        seconds, walk = time.perf_counter() - started, self.count() - before - self.sweep
        assert found == []
        assert self.sweep_pages > 0
        before = self.count()
        ref = ItemRef(first[0].external_id, first[0].path)
        await FileShareConnector().permissions(src, ref)
        permissions = self.count() - before
        pages = len(starts)
        print(
            f"\ncost {label}: walk {walk / FILES:.1f}, sweep {self.sweep / FILES:.1f}, "
            f"permissions {permissions} per file; {pages} pages; full pass {seconds:.2f} s"
        )
        return walk, self.sweep, permissions, pages


async def test_smb_requests_are_bounded_by_the_depth(monkeypatch: pytest.MonkeyPatch) -> None:
    wires = smb_support.count_wires(monkeypatch)
    for area in smb_support.area_fixture():
        _tree(area.root)
        src = smb_support.smb_source(area.stand, area.name)
        measured = Measured(wires.total, monkeypatch)
        walk, swept, permissions, pages = await measured.run(src, "smb")
        assert walk <= FILES * PER_FILE + DIRECTORIES * LISTING + GROUP + pages * ROOT_COST
        assert swept <= FILES * PER_FILE + GROUP
        assert permissions == ACCESS


async def test_smb_requests_of_a_reconcile_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    """``discover`` reads every file, known or not (``docs/work/M12-71.md`` criterion 1)."""
    wires = smb_support.count_wires(monkeypatch)
    for area in smb_support.area_fixture():
        _tree(area.root)
        started = time.perf_counter()
        result = await support.discover(smb_support.smb_source(area.stand, area.name), guard=False)
        seconds, asked = time.perf_counter() - started, wires.total()
        print(f"\ncost smb: discover {asked / FILES:.1f} per file; {seconds:.2f} s")
        assert len(result.items) == FILES
        assert asked <= (
            FILES * (READ_FILE + OPEN_IN_LISTING) + DIRECTORIES * LISTING + GROUP + ROOT_COST
        )


async def test_local_system_calls(
    open_root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    support.needs_known_evidence()
    _tree(open_root)
    extra: dict[str, object] = {"principal_host": smb_support.PRINCIPAL_HOST}
    src = support.source_with(open_root, extra)
    measured = Measured(lambda: len(recorder.calls), monkeypatch)
    walk, swept, permissions, _ = await measured.run(src, "local")
    assert walk > 0
    assert swept > 0
    assert permissions > 0
