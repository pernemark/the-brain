"""A worker that is killed around the ref transaction of one sync (M12-108 criterion 4,
M12-114 criteria 1 and 2).

``python -m tests.core.git_history_kill ROOT REPOSITORY before|in|after|orphan [BRANCH [GATE]]``:
syncs BRANCH (``main``) of the local REPOSITORY into the mirrors under ROOT, with
``require_related``, and dies by ``SIGKILL``: before ``git update-ref`` starts, while it holds
every lock (``in``; it is killed too, and the transaction is left in ``ROOT/transaction``), or
when it has ended. ``orphan``: it dies while ``update-ref`` holds every lock and goes on; that
one commits once the file GATE exists. Test code only."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from brain.core.git_calls import GitCall, GitResult
from brain.testing.fake_git import local_mirrors
from tests.core.git_support import SOURCE, RecordingRunner, subcommand

URL = "https://git.test/org/repo.git"
# All but ``commit`` goes to the real call; ``commit`` follows when the gate is there.
GATED = (
    'gate=$1; shift; { cat; while [ ! -e "$gate" ]; do sleep 0.05; done; echo commit; }'
    ' | "$@" >/dev/null 2>&1'
)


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


async def _leave_running(runner: RecordingRunner, root: Path, call: GitCall, gate: str) -> None:
    """The call itself, run by the real runner, held before its ``commit``."""
    assert call.stdin is not None
    held = replace(
        call,
        argv=("/bin/sh", "-c", GATED, "sh", gate, *call.argv),
        stdin=call.stdin.removesuffix(b"commit\n"),
    )
    running = asyncio.create_task(runner.inner.run(held))
    lock = root / str(SOURCE) / "r1.git" / "refs" / "brain" / "synced.lock"
    while not lock.exists():
        assert not running.done(), running.result()
        await asyncio.sleep(0.01)
    _die()


async def main(root: Path, repository: Path, when: str, branch: str, gate: str) -> None:
    runner = RecordingRunner()

    async def answer(call: GitCall) -> GitResult | None:
        if subcommand(call) != "update-ref":
            return None
        if when == "orphan":
            await _leave_running(runner, root, call, gate)
        if when == "in":
            assert call.stdin is not None
            (root / "transaction").write_bytes(call.stdin)
            _prepare_only(call)
        elif when == "after":
            assert (await runner.inner.run(call)).status == 0
        _die()
        return None

    runner.answer = answer
    store = local_mirrors(SOURCE, root, {URL: repository}, runner=runner)
    await store.sync("r1", URL, branches=[branch], require_related=True)


if __name__ == "__main__":
    root_arg, repository_arg, when_arg, *rest = sys.argv[1:]
    branch_arg, gate_arg = [*rest, *("main", "")[len(rest) :]]
    asyncio.run(main(Path(root_arg), Path(repository_arg), when_arg, branch_arg, gate_arg))
