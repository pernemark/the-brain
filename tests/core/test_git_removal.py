"""The deletion of a mirror (M13-22 decision 2 and its amendment, point 2): in a thread, so that the
event loop goes on, and under the mirror's lock until the thread has ended, however often the
caller is cancelled. No service, synthetic files. States and barriers decide, no time.

Mutations: the deletion on the event loop; the lock given back before it has ended; a second
cancellation that ends the waiting."""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.core.connector_errors import MirrorFailed
from tests.core.git_support import SOURCE
from tests.core.mirror_removal_support import (
    BOUND,
    HeldRemoval,
    impatient,
    lock_taken,
    mirror_of,
)

pytestmark = pytest.mark.anyio

KEY = "r1"


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Iterator[HeldRemoval]:
    made = HeldRemoval(monkeypatch)
    yield made
    made.go.set()  # a test that failed leaves no thread behind


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return mirror_of(tmp_path, SOURCE, KEY).parent


async def turns() -> None:
    """Whatever a cancellation starts on the event loop has had its turn."""
    for _ in range(50):
        await asyncio.sleep(0)


async def removing(root: Path, held: HeldRemoval) -> asyncio.Task[None]:
    """A removal that has come to its barrier. That this returns shows that the loop goes on."""
    task = asyncio.create_task(impatient(root, SOURCE).remove(KEY))
    assert await asyncio.to_thread(held.reached.wait, BOUND)
    return task


async def test_the_event_loop_goes_on_while_a_mirror_goes(
    tmp_path: Path, folder: Path, held: HeldRemoval
) -> None:
    task = await removing(tmp_path, held)
    assert threading.main_thread() not in held.threads
    assert await lock_taken(tmp_path, SOURCE, KEY)
    held.go.set()
    await asyncio.wait_for(task, BOUND)
    assert os.listdir(folder) == []


async def test_no_cancellation_gives_the_lock_back_while_files_go(
    tmp_path: Path, folder: Path, held: HeldRemoval, monkeypatch: pytest.MonkeyPatch
) -> None:
    given_back: list[bool] = []
    close = os.close

    def closed(fd: int) -> None:
        if os.readlink(f"/proc/self/fd/{fd}").startswith(str(folder / f"{KEY}.lock")):
            given_back.append((folder / f"{KEY}.git").exists())
        close(fd)

    task = await removing(tmp_path, held)
    for _ in range(3):
        task.cancel()
        await turns()
        assert not task.done()
        assert await lock_taken(tmp_path, SOURCE, KEY)
    monkeypatch.setattr(os, "close", closed)
    held.go.set()
    await asyncio.wait_for(asyncio.wait({task}), BOUND)
    assert task.cancelled()
    assert given_back == [False]  # once, and the mirror was gone
    assert os.listdir(folder) == []


@pytest.mark.parametrize("cancelled", [False, True])
async def test_a_deletion_that_does_not_work(
    tmp_path: Path, folder: Path, held: HeldRemoval, cancelled: bool
) -> None:
    """It is reported with a fixed text, and a cancellation still comes out as one."""
    held.error = OSError("LEAK-CANARY-TEXT")
    task = await removing(tmp_path, held)
    if cancelled:
        task.cancel()
        await turns()
    held.go.set()
    await asyncio.wait_for(asyncio.wait({task}), BOUND)
    if cancelled:
        assert task.cancelled()
    else:
        error = task.exception()
        assert isinstance(error, MirrorFailed)
        assert (error.reason, str(error)) == ("storage", "the Git mirror storage is not usable")
    assert (folder / f"{KEY}.git").is_dir()
    assert not await lock_taken(tmp_path, SOURCE, KEY)
