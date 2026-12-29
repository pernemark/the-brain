"""A worker that is killed around the ref transaction of one sync (M12-108 criterion 4).

``python -m tests.core.git_history_kill ROOT REPOSITORY before|in|after``: syncs ``main`` of
the local REPOSITORY into the mirrors under ROOT and dies by ``SIGKILL``: before ``git
update-ref`` starts, while it holds every lock (``in``; it is killed too), or when it has ended.
Test code only."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

from brain.core.git_calls import GitCall, GitResult
from brain.testing.fake_git import local_mirrors
from tests.core.git_support import SOURCE, RecordingRunner, subcommand

URL = "https://git.test/org/repo.git"


def _die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


def _prepare_only(call: GitCall) -> None:
    assert call.stdin is not None
    child = subprocess.Popen(
        call.argv,
        env=dict(call.env),
        cwd=call.cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert child.stdin is not None
    assert child.stdout is not None
    child.stdin.write(call.stdin.removesuffix(b"commit\n"))
    child.stdin.flush()
    assert child.stdout.readline() == b"start: ok\n"
    assert child.stdout.readline() == b"prepare: ok\n"
    child.kill()
    child.wait()


async def main(root: Path, repository: Path, when: str) -> None:
    runner = RecordingRunner()

    async def answer(call: GitCall) -> GitResult | None:
        if subcommand(call) != "update-ref":
            return None
        if when == "in":
            _prepare_only(call)
        elif when == "after":
            assert (await runner.inner.run(call)).status == 0
        _die()
        return None

    runner.answer = answer
    store = local_mirrors(SOURCE, root, {URL: repository}, runner=runner)
    await store.sync("r1", URL, branches=["main"])


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]))
