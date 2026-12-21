"""``fetch`` (``docs/work/M04-6.md`` criterion 11)."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.connectors.files import support
from tests.connectors.files.support import file_id, write

from brain.connectors.files import FileShareConnector, local_read, walk
from brain.connectors.files.backend import BackendFailure, Unreadable
from brain.connectors.files.errors import ItemUnavailable, ReadFailed
from brain.core.connector_api import ItemDenied, ItemGone, ItemRef, ItemTooLarge

pytestmark = pytest.mark.anyio


async def test_a_fetched_item(root: Path) -> None:
    path = write(root, "dir/Report One.PDF", b"%PDF synthetic")
    src = support.source(root)
    ref = ItemRef(file_id(path), "dir/Report One.PDF", "sha256:old")
    before = datetime.now(UTC)
    item = await support.fetch(src, ref)
    after = datetime.now(UTC)
    assert item.ref == ref
    assert item.content == b"%PDF synthetic"
    assert item.source_revision == "sha256:" + item.content_hash
    assert item.content_hash == hashlib.sha256(b"%PDF synthetic").hexdigest()
    assert item.media_type == "application/pdf"
    assert item.title == "Report One.PDF"
    assert item.path == "dir/Report One.PDF"
    assert item.canonical_url == support.BASE_URL + "dir/Report%20One.PDF"
    assert item.owner is None
    assert before <= item.fetched_at <= after


async def test_fetched_at_is_the_platform_clock(root: Path) -> None:
    path = write(root, "future.txt", b"from the future")
    ahead = int((datetime.now(UTC) + timedelta(days=3650)).timestamp() * 1e9)
    os.utime(path, ns=(ahead, ahead))
    before = datetime.now(UTC)
    item = await support.fetch(support.source(root), ItemRef(file_id(path), "future.txt"))
    assert before <= item.fetched_at <= datetime.now(UTC)
    assert type(item.fetched_at) is datetime
    assert item.fetched_at.tzinfo is UTC


async def test_a_ref_without_a_path_or_with_a_malformed_id(root: Path) -> None:
    path = write(root, "a.txt")
    src = support.source(root)
    number = os.lstat(path).st_ino
    for ref in (
        ItemRef(f"fid:{number}"),
        ItemRef(f"fid:0{number}", "a.txt"),
        ItemRef(f"fid:{number}x", "a.txt"),
        ItemRef("a.txt", "a.txt"),
    ):
        with pytest.raises(ItemUnavailable):
            await support.fetch(src, ref, guard=False)


async def test_what_is_not_a_regular_file(root: Path, outside: Path) -> None:
    write(root, "d/f.txt")
    os.symlink(outside, root / "link")
    os.symlink("d/f.txt", root / "flink")
    os.mkfifo(root / "pipe")
    write(root, "one")
    os.link(root / "one", root / "two")
    src = support.source(root)
    for name in ("d", "link", "flink", "pipe", "one", "two"):
        with pytest.raises(ItemUnavailable):
            await support.fetch(src, ItemRef(file_id(root / name), name), guard=False)


async def test_a_missing_path_is_unavailable_never_gone(root: Path) -> None:
    path = write(root, "a.txt")
    ref = ItemRef(file_id(path), "a.txt")
    path.unlink()
    with pytest.raises(ItemUnavailable) as raised:
        await support.fetch(support.source(root), ref, guard=False)
    assert not isinstance(raised.value, ItemGone)


async def test_too_large_and_denied(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(root, "a.txt", b"12345")
    src = support.source(root, limit=4)
    with pytest.raises(ItemTooLarge):
        await support.fetch(src, ItemRef(file_id(path), "a.txt"), guard=False)

    def denied(*args: Any) -> int:
        raise Unreadable

    monkeypatch.setattr(local_read, "reopen", denied)
    with pytest.raises(ItemDenied):
        await support.fetch(support.source(root), ItemRef(file_id(path), "a.txt"), guard=False)


async def test_any_other_failure_is_a_read_failure(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(root, "a.txt")

    def broken(*args: Any) -> bytes:
        raise BackendFailure

    monkeypatch.setattr(local_read, "read_bounded", broken)
    with pytest.raises(ReadFailed):
        await support.fetch(support.source(root), ItemRef(file_id(path), "a.txt"), guard=False)


async def test_without_o_path_the_read_fails_closed(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(root, "a.txt")
    monkeypatch.delattr(os, "O_PATH")
    with pytest.raises(ReadFailed):
        await FileShareConnector().fetch(support.source(root), ItemRef(file_id(path), "a.txt"))


async def test_without_proc_the_read_fails_closed(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(root, "a.txt")
    monkeypatch.setattr(local_read, "PROC_FD", "/nonexistent-proc/self/fd/")
    with pytest.raises(ReadFailed):
        await FileShareConnector().fetch(support.source(root), ItemRef(file_id(path), "a.txt"))


async def test_a_path_deeper_than_any_listed_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The walk lists files at most ``MAX_DEPTH + 1`` segments deep; fetch refuses a deeper path
    before any read, though the backend itself would open it."""
    monkeypatch.setattr(walk, "MAX_DEPTH", 3)
    listed = write(root, "a/b/c/f", b"listed")
    deeper = write(root, "a/b/c/d/f", b"never listed")
    src = support.source(root)
    item = await support.fetch(src, ItemRef(file_id(listed), "a/b/c/f"))
    assert item.content == b"listed"
    with pytest.raises(ItemUnavailable):
        await support.fetch(src, ItemRef(file_id(deeper), "a/b/c/d/f"), guard=False)
