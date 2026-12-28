"""What is left of a file must not see the next one (M07-16 decision 3; I/O: it kills processes and
empties directories).

The child cannot be trusted to end what it started, so after each file the service kills every
process it may signal but itself and looks, by ``/proc``, until no process of its user (or of the
child's) is left, and empties what can be written. Only the first process of a PID namespace does
this: anywhere else it would kill the processes of the machine. What it cannot end or remove makes
the answer ``False``, and the service then ends itself.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import stat
import time
from collections.abc import Collection

# All that a read-only container can write.
WRITABLE = ("/tmp", "/dev/shm")
ROUNDS = 100
_PAUSE_SECONDS = 0.02


def is_first_process() -> bool:
    return os.getpid() == 1


def is_left(status: str, users: Collection[int]) -> bool:
    """Whether the ``/proc/<pid>/status`` text is of a process of one of ``users``, by any of its
    four user ids, that still runs: a zombie runs nothing."""
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    state = fields["State"].split()[0]
    return state not in ("Z", "X") and any(int(uid) in users for uid in fields["Uid"].split())


def _read(path: str) -> str:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        return os.read(descriptor, 65536).decode("utf-8", errors="replace")
    finally:
        os.close(descriptor)


def _left(users: Collection[int]) -> list[int]:
    found: list[int] = []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            text = _read(f"/proc/{name}/status")
        except (FileNotFoundError, ProcessLookupError):
            continue  # it has ended
        if is_left(text, users):
            found.append(int(name))
    return found


def _reap() -> None:
    """Collect the dead that have become children of this first process."""
    with contextlib.suppress(ChildProcessError):
        while os.waitpid(-1, os.WNOHANG) != (0, 0):
            pass


def end_others(users: Collection[int]) -> bool:
    """Kill until no other process of ``users`` is left; ``False`` if one stays. Call it only when
    no child of this process is waited for elsewhere."""
    if not is_first_process():
        raise RuntimeError("only the first process of a PID namespace ends the others")
    for _ in range(ROUNDS):
        _reap()
        if not _left(users):
            return True
        # All at once, by the kernel, so none forks away between a look and a signal. It spares
        # this process.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(-1, signal.SIGKILL)
        time.sleep(_PAUSE_SECONDS)
    _reap()
    return not _left(users)


def _open_up(path: str) -> None:
    """Make every directory under ``path`` one that can be listed and changed."""
    if stat.S_ISDIR(os.lstat(path).st_mode):
        os.chmod(path, stat.S_IRWXU)
        with os.scandir(path) as entries:
            below = [entry.path for entry in entries if entry.is_dir(follow_symlinks=False)]
        for each in below:
            _open_up(each)


def empty(directories: Collection[str] = WRITABLE) -> bool:
    """Remove everything in ``directories``, following no link; ``False`` if something stays."""
    try:
        for directory in directories:
            if not os.path.isdir(directory):
                continue
            for name in os.listdir(directory):
                path = os.path.join(directory, name)
                if stat.S_ISDIR(os.lstat(path).st_mode):
                    _open_up(path)
                    shutil.rmtree(path)
                else:
                    os.unlink(path)
            if os.listdir(directory):
                return False
    except (OSError, RecursionError):
        return False
    return True


def sweep(users: Collection[int]) -> bool:
    """Both, processes first, so that nothing writes while the directories are emptied."""
    return end_others(users) and empty()
