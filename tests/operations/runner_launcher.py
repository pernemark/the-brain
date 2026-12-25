"""The request runner as its entry point runs it, whose work stops at a barrier (M13-22).

``python -m tests.operations.runner_launcher WHERE DIRECTORY``: work that comes to the barrier
writes ``DIRECTORY/held`` and waits for good. ``WHERE``: ``blob``, before the first object of a
purge goes; ``repair``, at the third row of a repair; ``mirror``, in the thread that deletes the
first mirror, after one file of it. ``often`` has no barrier, and looks for a request all the time.

An hour is what the process gives to work that it has cancelled, so that a slow database decides
nothing; at ``mirror`` it is as good as nothing, since that thread never ends, and at
``mirror twice`` the hour again. The network guard is installed first. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path
from typing import Any

from brain.core import git_mirror, operator_request_loop
from brain.core.git_location import remove_tree
from brain.core.s3_content_store import S3ContentStore
from brain.operations import request_runner
from brain.testing import netguard


def launch(where: str, directory: Path) -> int:
    netguard.install()

    def held() -> None:
        (directory / "held").touch()

    def removal(path: Path) -> None:
        first = min(each for each in path.rglob("*") if each.is_file())
        first.unlink()
        held()
        threading.Event().wait()
        remove_tree(path)

    setattr(request_runner, "STOP_SECONDS", 0.1 if where == "mirror" else 3600.0)  # noqa: B010 (Final)
    if where == "often":
        setattr(operator_request_loop, "EVERY_SECONDS", 0.05)  # noqa: B010
        return request_runner.main([])
    if where in ("mirror", "mirror twice"):
        setattr(git_mirror, "remove_tree", removal)  # noqa: B010 (a name that it imports)
        return request_runner.main([])
    name, at = {"blob": ("delete", 1), "repair": ("exists", 3)}[where]
    real, calls = getattr(S3ContentStore, name), 0

    async def waiting(store: S3ContentStore, *given: Any, **named: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == at:
            held()
            await asyncio.Event().wait()
        return await real(store, *given, **named)

    setattr(S3ContentStore, name, waiting)
    return request_runner.main([])


if __name__ == "__main__":
    sys.exit(launch(sys.argv[1], Path(sys.argv[2])))
