"""The spool contract (M08-5 criterion 3), on a directory of the test. Synthetic data only."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

import pytest

from brain.search.code_spool import Spool
from brain.search.search_errors import SpoolFailed

pytestmark = pytest.mark.anyio

SOURCE = UUID(int=5)
NAME = f"brain-{SOURCE}-r1"
OTHER = f"brain-{SOURCE}-r12"
A, B = "a" * 64, "b" * 64


async def put(spool: Path, name: str, suffix: str, content: bytes = b"") -> None:
    with Spool(spool).draft(name) as draft:
        draft.file.write(content)
        await draft.sync()
        draft.publish(suffix)


async def test_spool_request_is_renamed_into_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str, bytes, int]] = []
    rename = os.rename

    def spy(source: Path, target: Path) -> None:
        (visible,) = os.listdir(tmp_path)
        mode = os.stat(source).st_mode & 0o777
        seen.append((visible, target.name, source.read_bytes(), mode))
        rename(source, target)

    monkeypatch.setattr(os, "rename", spy)
    before = os.umask(0o077)
    try:
        await put(tmp_path, NAME, f"{A}.tar", b"synthetic")
    finally:
        os.umask(before)
    ((visible, target, content, mode),) = seen
    assert visible.startswith(".")
    assert (target, content, mode) == (f"{NAME}.{A}.tar", b"synthetic", 0o640)
    assert os.listdir(tmp_path) == [target]
    assert (tmp_path / target).stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("suffix", [f"{B}.tar", "delete"])
async def test_spool_supersedes_pending_requests(tmp_path: Path, suffix: str) -> None:
    kept = [f"{OTHER}.{A}.tar", f"{OTHER}.delete", f"{NAME}.txt", f".{NAME}.{A}.tar"]
    for name in [f"{NAME}.{A}.tar", f"{NAME}.delete", *kept]:
        (tmp_path / name).touch()
    await put(tmp_path, NAME, suffix)
    assert sorted(os.listdir(tmp_path)) == sorted([f"{NAME}.{suffix}", *kept])


async def test_an_unpublished_draft_is_removed(tmp_path: Path) -> None:
    async def crash() -> None:
        with Spool(tmp_path).draft(NAME) as draft:
            draft.file.write(b"half")
            raise RuntimeError

    with pytest.raises(RuntimeError):
        await crash()
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize("suffix", ["tar", f"{A}.tar\n", f"{A}.tgz", "delete/x", f"{A[:-1]}.tar"])
async def test_only_request_names_are_published(tmp_path: Path, suffix: str) -> None:
    with pytest.raises(ValueError, match="request name"):
        await put(tmp_path, NAME, suffix)
    assert os.listdir(tmp_path) == []


def test_pending_requests_of_a_source(tmp_path: Path) -> None:
    foreign = f"brain-{UUID(int=6)}-r3"
    left = f".{NAME}.0011.tmp"
    others = [f"{foreign}.delete", f".{foreign}.0011.tmp", "note"]
    for name in [f"{NAME}.{A}.tar", f"{OTHER}.delete", left, *others]:
        (tmp_path / name).touch()
    assert Spool(tmp_path).pending(SOURCE).keys() == {"r1", "r12"}
    assert not (tmp_path / left).exists()
    assert all((tmp_path / name).exists() for name in others)


def test_a_file_error_is_one_fixed_error(tmp_path: Path) -> None:
    missing = Spool(tmp_path / "SPOOL-CANARY")
    calls: list[Callable[[], object]] = [
        lambda: missing.pending(SOURCE),
        lambda: missing.clear(NAME),
        lambda: missing.draft(NAME).__enter__(),
    ]
    for call in calls:
        with pytest.raises(SpoolFailed) as caught:
            call()
        assert str(caught.value) == SpoolFailed.text
        assert caught.value.__suppress_context__
