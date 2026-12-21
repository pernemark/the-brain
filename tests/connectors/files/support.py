"""Helpers for the file-share connector tests: sources, kit checks, a fake clock, fixture trees.

Every tree is synthetic and lives in a test's own temporary directory. Every ``Discovery``,
``ChangeBatch`` and ``FetchedItem`` obtained through :func:`discover`, :func:`changes` and
:func:`fetch` passes the kit's value rules (``value-type`` and ``text-value``) and, run again
through a test-local ``Registry``/``CheckedConnector``, has no refused entry
(``docs/work/M04-6.md`` criterion 14, decision 10).
"""

from __future__ import annotations

import os
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from brain.connectors.files import FileShareConnector, local_backend
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    CheckedConnector,
    Checkpoint,
    Discovery,
    FetchedItem,
    ItemRef,
    Registry,
    SecretReader,
    Source,
    SourceLimits,
)
from brain.testing import connector_contract_values as kit

BASE_URL = "https://files.example.test/share/"
OUTSIDE_CANARY = b"LEAK-CANARY-OUT-CONTENT"
OUTSIDE_NAME = "LEAK-CANARY-OUT-0"
MARGIN = local_backend.CLOCK_MARGIN_NS
MAX_PAGES = 10_000


def _no_secret(name: str) -> str:
    raise AssertionError("the file-share connector reads no secret")


def source(share_root: Path | str, /, limit: int | None = None, **extra: object) -> Source:
    return source_with(share_root, extra, limit)


def source_with(
    share_root: Path | str, extra: dict[str, object], limit: int | None = None
) -> Source:
    config: dict[str, object] = {"backend": "local", "root": str(share_root), "base_url": BASE_URL}
    config.update(extra)
    limits = SourceLimits() if limit is None else SourceLimits(max_item_bytes=limit)
    return Source(uuid.uuid4(), "files", config, SecretReader(_no_secret), limits)


def checked_connector() -> CheckedConnector:
    registry = Registry()
    registry.register("files", FileShareConnector)
    return registry.get("files")()


def check_discovery(result: Discovery) -> None:
    kit.discovery(result)
    kit.discovery_text(result)


def check_batch(batch: ChangeBatch) -> None:
    changes, checkpoint, _ = kit.change_batch(batch)
    kit.batch_text(changes, checkpoint)
    assert not any(c.change_key.startswith("refused:") for c in changes)


def check_fetched(item: FetchedItem) -> None:
    kit.fetched(item)
    kit.fetched_text(item)


async def discover(src: Source, guard: bool = True) -> Discovery:
    result = await FileShareConnector().discover(src)
    check_discovery(result)
    if guard:
        checked = await checked_connector().discover(src)
        assert checked.refused_items == ()
        assert checked.refused_collections == ()
    return result


async def changes(src: Source, checkpoint: Checkpoint | None, guard: bool = True) -> ChangeBatch:
    batch = await FileShareConnector().changes(src, checkpoint)
    check_batch(batch)
    if guard:
        checked = await checked_connector().changes(src, checkpoint)
        assert checked.refused == ()
    return batch


async def fetch(src: Source, ref: ItemRef, guard: bool = True) -> FetchedItem:
    item = await FileShareConnector().fetch(src, ref)
    check_fetched(item)
    if guard:
        again = await checked_connector().fetch(src, ref)
        assert again.content == item.content
    return item


async def full_pass(
    src: Source, checkpoint: Checkpoint | None = None, guard: bool = True
) -> tuple[list[Change], list[Checkpoint], Checkpoint]:
    """Every change of one pass, the checkpoint each call started from, and the final one."""
    found: list[Change] = []
    starts: list[Checkpoint | None] = []
    current = checkpoint
    for _ in range(MAX_PAGES):
        starts.append(current)
        batch = await changes(src, current, guard)
        found.extend(batch.changes)
        assert batch.next_checkpoint != current, "the checkpoint did not move"
        current = batch.next_checkpoint
        if batch.complete:
            return found, [s for s in starts if s is not None], current
    raise AssertionError("the pass did not complete")


class Clock:
    """The backend clock as tests set it; ``None`` reads the platform clock."""

    def __init__(self) -> None:
        self.value: int | None = None

    async def now_ns(self, _backend: object) -> int:
        return time.time_ns() if self.value is None else self.value


def settle() -> int:
    """Wait past the kernel's coarse timestamp tick and return the platform time."""
    time.sleep(0.05)
    now = time.time_ns()
    time.sleep(0.05)
    return now


def write(root: Path, rel: str, data: bytes = b"synthetic") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


def ids(result: Discovery) -> dict[str, tuple[str, str, str | None]]:
    """path -> (external_id, status, reason) of every discovered item."""
    return {str(i.ref.path): (i.ref.external_id, i.status, i.reason) for i in result.items}


def file_id(path: Path) -> str:
    return f"fid:{os.lstat(path).st_ino}"


@contextmanager
def umask_zero() -> Iterator[None]:
    old = os.umask(0)
    try:
        yield
    finally:
        os.umask(old)


def is_root() -> bool:
    """True when this process reads a file whatever its mode (root, or ``CAP_DAC_OVERRIDE``)."""
    with tempfile.TemporaryDirectory() as directory:
        probe = Path(directory) / "probe"
        probe.write_bytes(b"")
        probe.chmod(0)
        try:
            os.close(os.open(probe, os.O_RDONLY))
        except PermissionError:
            return False
        return True
