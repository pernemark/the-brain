"""What is left of a file must not see the next one (M07-16 decision 3; I/O: it kills processes and
empties directories).

The child cannot be trusted to end what it started, so after each file the service kills every
process it may signal but itself, always and before it looks, repeats that until ``/proc`` shows no
process of its user (or of the child's), and empties what can be written. Only the first process of
a PID namespace does this: anywhere else it would kill the processes of the machine. What it cannot
end or remove makes the answer ``False``, and the service then ends itself.
"""

from __future__ import annotations

import contextlib
import os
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
    four user ids, that still runs. ``Z`` is the state of the main thread alone: with other threads
    it is not an ended process."""
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    state = fields["State"].split()[0]
    ended = state in ("Z", "X") and int(fields["Threads"]) <= 1
    return not ended and any(int(uid) in users for uid in fields["Uid"].split())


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
        # All at once, by the kernel, so none forks away from it. It spares this process. Before
        # the first look too: a look is no proof that nothing is there.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(-1, signal.SIGKILL)
        _reap()
        if not _left(users):
            return True
        time.sleep(_PAUSE_SECONDS)
    return False


def _remove(top: int, name: str) -> list[str]:
    """Remove ``name`` in the directory ``top``. A directory's own directories are first moved up
    into ``top``; their new names are returned. So a tree of any depth takes no recursion and no
    long path."""
    if not stat.S_ISDIR(os.lstat(name, dir_fd=top).st_mode):
        os.unlink(name, dir_fd=top)
        return []
    os.chmod(name, stat.S_IRWXU, dir_fd=top)
    moved = []
    inside = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=top)
    try:
        for each in os.listdir(inside):
            if stat.S_ISDIR(os.lstat(each, dir_fd=inside).st_mode):
                os.chmod(each, stat.S_IRWXU, dir_fd=inside)  # or it cannot be moved
                moved.append(os.urandom(16).hex())
                os.rename(each, moved[-1], src_dir_fd=inside, dst_dir_fd=top)
            else:
                os.unlink(each, dir_fd=inside)
    finally:
        os.close(inside)
    os.rmdir(name, dir_fd=top)
    return moved


def empty(directories: Collection[str] = WRITABLE) -> bool:
    """Remove everything in ``directories``, following no link; ``False`` if something stays."""
    try:
        for directory in directories:
            if not os.path.isdir(directory):
                continue
            top = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                names = os.listdir(top)
                while names:
                    names += _remove(top, names.pop())
                if os.listdir(top):
                    return False
            finally:
                os.close(top)
    except OSError:
        return False
    return True


def sweep(users: Collection[int]) -> bool:
    """Both, processes first, so that nothing writes while the directories are emptied."""
    return end_others(users) and empty()
