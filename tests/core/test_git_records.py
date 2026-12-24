"""The store's ``git mirror failed`` record (``docs/work/M12-61.md``): a blob over the caller's
bound is an answer and writes none; a failed call and a limit of the store write one."""

from __future__ import annotations

import dataclasses
import logging
import random
import zlib
from pathlib import Path

import pytest

from brain.core import git_reads
from brain.core.connector_errors import MirrorFailed, ResponseTooLarge
from brain.core.git_calls import GitCall, GitResult
from brain.core.git_process import ProcessRunner
from brain.testing.fake_git import local_mirrors, make_repository
from tests.core.git_support import (  # noqa: F401
    SOURCE,
    RecordingRunner,
    git,
    git_version,
    subcommand,
)
from tests.core.test_git_reads import URL, _mirror

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]
CONTENT = b"synthetic line\n" * 20
SIZE = len(CONTENT)
MiB = 1024 * 1024


def records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "brain.core.git"]


def one_record(caplog: pytest.LogCaptureFixture, reason: str, operation: str) -> None:
    (record,) = records(caplog)
    assert record.levelno == logging.WARNING
    assert record.getMessage() == "git mirror failed"
    assert getattr(record, "fields") == {  # noqa: B009
        "source_id": str(SOURCE),
        "reason": reason,
        "operation": operation,
    }


async def test_over_the_callers_bound_is_not_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Criterion 2: at the bound the bytes, one byte over it the error of before and no record."""
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": CONTENT}])
    mirror = await _mirror(tmp_path, repo)
    (entry,) = await mirror.tree(ids[0])
    caplog.set_level(logging.DEBUG, logger="brain.core.git")
    assert await mirror.blob(entry.sha, max_bytes=SIZE) == CONTENT
    assert await mirror.read_path(ids[0], b"a", max_bytes=SIZE) == CONTENT
    for call in (
        mirror.blob(entry.sha, max_bytes=SIZE - 1),
        mirror.read_path(ids[0], b"a", max_bytes=SIZE - 1),
    ):
        with pytest.raises(ResponseTooLarge) as info:
            await call
        assert type(info.value) is ResponseTooLarge
        assert info.value.reason == "too_large"
        assert info.value.__cause__ is None
        assert info.value.__context__ is None
    assert records(caplog) == []


async def test_mirror_over_its_limit_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Criterion 3: the store's limit at ``sync``."""
    repo = tmp_path / "repo.git"
    await make_repository(repo, [{b"big": random.Random(7).randbytes(MiB + MiB // 2)}])
    root = tmp_path / "mirrors"
    root.mkdir()
    store = local_mirrors(SOURCE, root, {URL: repo}, git_max_mirror_bytes=MiB)
    with pytest.raises(ResponseTooLarge):
        await store.sync("r1", URL, branches=["main"])
    one_record(caplog, "too_large", "sync")


@pytest.mark.parametrize("operation", ["blob", "read_path"])
async def test_store_limit_at_a_read_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, operation: str
) -> None:
    """Decision 2: a ``git`` call that the store's own file bound stopped."""
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": CONTENT}])
    runner = RecordingRunner()
    mirror = await _mirror(tmp_path, repo, runner)
    (entry,) = await mirror.tree(ids[0])

    async def stopped(call: GitCall) -> GitResult | None:
        if subcommand(call) != "cat-file" or "blob" not in call.argv:
            return None
        real = await ProcessRunner(1).run(call)
        return dataclasses.replace(real, status=1, too_large=True)

    runner.answer = stopped
    call = (
        mirror.blob(entry.sha, max_bytes=SIZE)
        if operation == "blob"
        else mirror.read_path(ids[0], b"a", max_bytes=SIZE)
    )
    with pytest.raises(ResponseTooLarge):
        await call
    one_record(caplog, "too_large", operation)


async def test_damaged_object_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Criterion 3: the blob's compressed data is cut short, so its type and size still read."""
    repo = tmp_path / "repo.git"
    content = bytes(range(256)) * 512
    ids = await make_repository(repo, [{b"a": content}])
    mirror = await _mirror(tmp_path, repo)
    (entry,) = await mirror.tree(ids[0])
    packed = zlib.compress(content)
    (pack,) = (tmp_path / "mirrors" / str(SOURCE) / "r1.git").rglob("*.pack")
    data = bytearray(pack.read_bytes())
    start = data.index(packed[:2])
    while zlib.decompressobj().decompress(bytes(data[start:]), 16) != content[:16]:
        start = data.index(packed[:2], start + 1)
    data[start + 40 : start + 60] = bytes(20)
    pack.chmod(0o600)
    pack.write_bytes(data)
    with pytest.raises(MirrorFailed) as info:
        await mirror.blob(entry.sha, max_bytes=len(content))
    assert info.value.reason in ("integrity", "git")
    assert await mirror.tree(ids[0]) == (entry,)  # the type and the size still read
    one_record(caplog, info.value.reason, "blob")


async def test_missing_commit_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    repo = tmp_path / "repo.git"
    await make_repository(repo, [{b"a": CONTENT}])
    mirror = await _mirror(tmp_path, repo)
    with pytest.raises(MirrorFailed) as info:
        await mirror.read_path("d" * 40, b"a", max_bytes=SIZE)
    assert info.value.reason == "not_found"
    one_record(caplog, "not_found", "read_path")


async def test_listing_over_its_limit_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo.git"
    ids = await make_repository(repo, [{b"a": CONTENT}])
    mirror = await _mirror(tmp_path, repo)
    monkeypatch.setattr(git_reads, "LISTING_BYTES", 8)
    with pytest.raises(MirrorFailed) as info:
        await mirror.tree(ids[0])
    assert info.value.reason == "too_many"
    one_record(caplog, "too_many", "tree")
