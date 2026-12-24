"""``permissions`` for a ref without a path (``docs/work/M04-8.md`` criterion 5, decision 5).

The path comes from the source's known items; the backend's access read then checks the file id
at that path. Every refusal is ``PermissionUnknown`` with the fixed text, before any file content
is read (the recorder sees no read). Synthetic trees only; every host under ``.test``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

import pytest

from brain.connectors.files import FileShareConnector
from brain.core.connector_api import (
    ConnectorError,
    ItemGone,
    ItemRef,
    KnownItem,
    KnownItemsUnavailable,
    PermissionUnknown,
    Source,
)
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import View, file_id, write

pytestmark = pytest.mark.anyio
HOST = "share.test"
UNKNOWN_TEXT = "the file share connector reports no permission evidence"
SHA = "sha256:" + "0" * 64


def _src(root: Path) -> Source:
    return support.source_with(root, {"principal_host": HOST})


def _known(src: Source, item_id: str, path: str, deleted: bool = False) -> None:
    support.view_of(src).put(KnownItem(item_id, path, deleted, SHA, None))


async def _strings(src: Source, ref: ItemRef) -> frozenset[str]:
    evidence = await FileShareConnector().permissions(src, ref)
    checked = await support.checked_connector().permissions(src, ref)
    assert checked.principals == evidence.principals
    return frozenset(evidence.principal_strings())


async def _unknown(src: Source, ref: ItemRef, recorder: OsRecorder) -> None:
    with pytest.raises(PermissionUnknown) as raised:
        await FileShareConnector().permissions(src, ref)
    assert str(raised.value) == UNKNOWN_TEXT
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert recorder.reads == []


async def test_a_live_known_item_gives_its_files_evidence(root: Path) -> None:
    support.needs_known_evidence()
    write(root, "d/f.txt")
    src = _src(root)
    item_id = file_id(root / "d" / "f.txt")
    _known(src, item_id, "d/f.txt")
    by_path = await _strings(src, ItemRef(item_id, "d/f.txt"))
    assert await _strings(src, ItemRef(item_id)) == by_path


async def test_refusals(root: Path, outside: Path, recorder: OsRecorder) -> None:
    write(root, "f.txt")
    write(root, "g.txt")
    write(root, "gone.txt")
    os.symlink(outside, root / "link")
    src = _src(root)
    f_id, g_id = file_id(root / "f.txt"), file_id(root / "g.txt")
    _known(src, g_id, "g.txt", deleted=True)
    gone_id = file_id(root / "gone.txt")
    os.unlink(root / "gone.txt")
    _known(src, gone_id, "gone.txt")
    swapped_id = "fid:1" if f_id != "fid:1" else "fid:2"
    _known(src, swapped_id, "f.txt")  # the path now holds another file id
    _known(src, "fid:3", "link/" + support.OUTSIDE_NAME)  # through a symbolic link
    _known(src, "fid:4", "%2E%2E/f.txt")  # an escaped "..": the decoder refuses it
    _known(src, "fid:5", "a%2Fb")  # an escaped "/"
    for ref in (
        ItemRef(f_id),  # unknown id (f.txt itself is not in the view)
        ItemRef(g_id),  # a deleted known item
        ItemRef(gone_id),
        ItemRef(swapped_id),
        ItemRef("fid:3"),
        ItemRef("fid:4"),
        ItemRef("fid:5"),
        ItemRef("fid:007"),
        ItemRef("x:1"),
    ):
        await _unknown(src, ref, recorder)
    assert recorder.violations == []


async def test_a_view_that_raises(root: Path, recorder: OsRecorder) -> None:
    write(root, "f.txt")
    src = support.bare(_src(root))
    with pytest.raises(KnownItemsUnavailable):
        await src.known.lookup([file_id(root / "f.txt")])
    await _unknown(src, ItemRef(file_id(root / "f.txt")), recorder)


class _SwappingView(View):
    """Exchanges the names of ``x`` and ``y`` right after answering its first lookup."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root
        self.swaps = 0

    async def lookup(self, external_ids: Sequence[str]) -> dict[str, KnownItem]:
        found = await super().lookup(tuple(external_ids))
        if self.swaps:
            return found
        os.rename(self.root / "x", self.root / "tmp")
        os.rename(self.root / "y", self.root / "x")
        os.rename(self.root / "tmp", self.root / "y")
        self.swaps += 1
        return found


async def test_never_the_evidence_of_another_file(root: Path, recorder: OsRecorder) -> None:
    """``x`` and ``y`` swap names between the lookup and the read: ``x``'s id now sits at
    ``y``'s known path and the reverse, so both are refused, never answered with the other's
    evidence (``x`` is closed to its owner, ``y`` open, so a mix-up would show)."""
    write(root, "x").chmod(0o600)
    write(root, "y").chmod(0o644)
    view = _SwappingView(root)
    src = support.with_view(_src(root), view)
    x_id, y_id = file_id(root / "x"), file_id(root / "y")
    view.put(KnownItem(x_id, "x", False, SHA, None))
    view.put(KnownItem(y_id, "y", False, SHA, None))
    for item_id in (x_id, y_id):
        await _unknown(src, ItemRef(item_id), recorder)
    assert view.swaps == 1


async def test_fetch_without_a_path(root: Path, recorder: OsRecorder) -> None:
    """``ItemGone`` only for a deleted known item (the kit's ``deleted-not-present``); a live,
    unknown or unanswerable one stays unavailable, as in M04-6, and nothing is read."""
    write(root, "f.txt")
    src = _src(root)
    f_id = file_id(root / "f.txt")
    _known(src, "fid:9", "gone.txt", deleted=True)
    _known(src, f_id, "f.txt")
    with pytest.raises(ItemGone) as raised:
        await FileShareConnector().fetch(src, ItemRef("fid:9"))
    assert str(raised.value) == "the file was deleted from the file share"
    assert raised.value.__context__ is None
    for source, ref in (
        (src, ItemRef(f_id)),
        (src, ItemRef("fid:10")),
        (support.bare(src), ItemRef("fid:9")),
    ):
        with pytest.raises(ConnectorError) as other:
            await FileShareConnector().fetch(source, ref)
        assert type(other.value) is not ItemGone
    assert recorder.reads == []
