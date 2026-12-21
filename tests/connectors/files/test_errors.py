"""Fixed-text errors with no chain, and no logging (``docs/work/M04-6.md`` criterion 13).

Every file and directory of the trees here is named with ``LEAK-CANARY-FS-<n>`` and the outside
tree with ``LEAK-CANARY-OUT-<n>``; each error path of criteria 2, 4, 7, 8 and 11 is driven with a
DEBUG handler on the root logger, and no log record, message, ``args``, ``__cause__``,
``__context__`` or ``repr`` may hold a canary.
"""

from __future__ import annotations

import errno
import logging
import os
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id

from brain.connectors.files import FileShareConnector, local_read
from brain.connectors.files.errors import (
    ConfigError,
    ItemUnavailable,
    ListingFailed,
    ReadFailed,
    RootUnavailable,
)
from brain.core.connector_api import ConnectorError, ItemRef, Source

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-"


class Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def records() -> Iterator[Records]:
    handler = Records()
    logger = logging.getLogger()
    old = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old)


def _tree(root: Path, outside: Path) -> dict[str, Path]:
    names = {f"LEAK-CANARY-FS-{n}": n for n in range(6)}
    paths = {name: root / name for name in names}
    paths["LEAK-CANARY-FS-0"].mkdir()
    inner = paths["LEAK-CANARY-FS-0"] / "LEAK-CANARY-FS-9"
    inner.write_bytes(b"LEAK-CANARY-FS-content")
    paths["inner"] = inner
    paths["LEAK-CANARY-FS-1"].write_bytes(b"x" * 100)
    os.symlink(outside / "LEAK-CANARY-OUT-1", paths["LEAK-CANARY-FS-2"])
    os.mkfifo(paths["LEAK-CANARY-FS-3"])
    os.link(outside / support.OUTSIDE_NAME, paths["LEAK-CANARY-FS-4"])
    (outside / "LEAK-CANARY-OUT-1").write_bytes(b"LEAK-CANARY-OUT-content")
    paths["LEAK-CANARY-FS-5"].write_bytes(b"small")
    return paths


def _clean(error: BaseException, records: Records) -> None:
    assert error.__cause__ is None
    assert error.__context__ is None
    for text in (str(error), repr(error), repr(error.args)):
        assert CANARY not in text
    assert [r for r in records.records if r.name.startswith("brain")] == []
    for record in records.records:
        assert CANARY not in record.getMessage()
        assert CANARY not in repr(record.args)


async def _raises(
    kind: type[ConnectorError], call: Callable[[], Awaitable[Any]], records: Records
) -> None:
    with pytest.raises(ConnectorError) as raised:
        await call()
    assert type(raised.value) is kind or isinstance(raised.value, kind)
    _clean(raised.value, records)


async def test_every_error_path_is_clean(
    root: Path,
    outside: Path,
    records: Records,
    recorder: OsRecorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _tree(root, outside)
    connector = FileShareConnector()
    src = support.source(root, limit=10)

    def fetch(name: str, path: str | None = None, src: Source = src) -> Callable[[], Any]:
        return lambda: connector.fetch(src, ItemRef(file_id(paths[name]), path or name))

    # Criterion 2: a configuration it refuses (the value never appears).
    for bad in ({"root": "LEAK-CANARY-FS-rel"}, {"base_url": "https://LEAK-CANARY-FS/"}):
        bad_src: Source = support.source_with(root, dict(bad))
        await _raises(ConfigError, lambda: connector.discover(bad_src), records)  # noqa: B023
        await _raises(ConfigError, lambda: connector.changes(bad_src, None), records)  # noqa: B023
        await _raises(ConfigError, fetch("LEAK-CANARY-FS-5", src=bad_src), records)
    # Criteria 4 and 11: symlink, FIFO, hard link, directory, missing, swapped id, a bad path.
    for name in ("LEAK-CANARY-FS-2", "LEAK-CANARY-FS-3", "LEAK-CANARY-FS-4", "LEAK-CANARY-FS-0"):
        await _raises(ItemUnavailable, fetch(name), records)
    await _raises(ItemUnavailable, fetch("inner", "LEAK-CANARY-FS-0/LEAK-CANARY-FS-8"), records)
    await _raises(ItemUnavailable, fetch("LEAK-CANARY-FS-5", "LEAK-CANARY-FS-2"), records)
    await _raises(ItemUnavailable, fetch("inner", "LEAK-CANARY-FS-%u0041"), records)
    # Criterion 7: too large.
    with pytest.raises(ConnectorError) as raised:
        await fetch("LEAK-CANARY-FS-1")()
    _clean(raised.value, records)

    # Criteria 8 and 11: a listing error and a read error carrying the name in an OSError.
    def failing(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        raise OSError(errno.EIO, "LEAK-CANARY-FS-io", "LEAK-CANARY-FS-0")

    with monkeypatch.context() as patch:
        patch.setattr(recorder, "open", failing)
        await _raises(RootUnavailable, lambda: connector.discover(src), records)

    real_stat = recorder.stat

    def stat_failing(path: Any, **kwargs: Any) -> Any:
        if path == b"LEAK-CANARY-FS-9":  # inside a directory: the listing fails
            raise OSError(errno.EIO, "LEAK-CANARY-FS-io", "LEAK-CANARY-FS-9")
        return real_stat(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(recorder, "stat", stat_failing)
        await _raises(ListingFailed, lambda: connector.discover(src), records)
        await _raises(ListingFailed, lambda: connector.changes(src, None), records)

    def read_failing(fd: int, size: int) -> bytes:
        raise OSError(errno.EIO, "LEAK-CANARY-FS-io", "LEAK-CANARY-FS-5")

    with monkeypatch.context() as patch:
        patch.setattr(recorder, "read", read_failing)
        await _raises(ReadFailed, fetch("LEAK-CANARY-FS-5"), records)

    # Defence in depth: an OSError that escaped a step is still a fixed-text failure.
    def escaped(*args: Any) -> bytes:
        raise OSError(errno.EIO, "LEAK-CANARY-FS-io", "LEAK-CANARY-FS-5")

    with monkeypatch.context() as patch:
        patch.setattr(local_read, "read_bounded", escaped)
        await _raises(ReadFailed, fetch("LEAK-CANARY-FS-5"), records)


@pytest.mark.parametrize("replace", ["removed", "a file", "a symlink"])
async def test_a_root_that_is_not_a_directory_is_unavailable(
    tmp_path: Path, records: Records, replace: str
) -> None:
    root = tmp_path.resolve() / "LEAK-CANARY-FS-root"
    elsewhere = tmp_path.resolve() / "LEAK-CANARY-FS-elsewhere"
    elsewhere.mkdir()
    (elsewhere / "LEAK-CANARY-FS-file").write_bytes(b"LEAK-CANARY-FS-content")
    if replace == "a file":
        root.write_bytes(b"LEAK-CANARY-FS-content")
    elif replace == "a symlink":
        root.symlink_to(elsewhere)
    src = support.source(root)
    connector = FileShareConnector()
    await _raises(RootUnavailable, lambda: connector.discover(src), records)
    await _raises(RootUnavailable, lambda: connector.changes(src, None), records)
