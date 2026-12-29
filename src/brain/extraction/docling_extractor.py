"""The child process that parses an Office file: its command, its environment, and how it is
started, read and ended (M07-5; I/O). Only the service of M07-16 (``office_service``) starts one.

The parse of untrusted content runs in ``docling_child``, a fresh interpreter with a fixed small
environment, its own resource limits and no network. The content goes on its stdin and the answer
comes back on its stdout (``docling_wire``); its stderr is discarded. The child leads a process
group of its own, which is killed as a whole when the extraction ends, and the child is waited for,
so none outlives its extraction.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from asyncio.subprocess import DEVNULL, PIPE, Process

from brain.extraction.document_policy import MAX_ENCODED_BYTES

MAX_OUTPUT_BYTES = MAX_ENCODED_BYTES
# Not ``-I``: its ``-E`` would make Python ignore ``PYTHONHASHSEED``. ``-P`` and ``-s`` keep the
# working directory and the user's site packages off the path.
CHILD_COMMAND = (sys.executable, "-P", "-s", "-m", "brain.extraction.docling_child")
# The child's whole environment: nothing of the worker's (no secret path, proxy or setting). One
# thread for numpy's libraries keeps the address space small and the same on every machine. The
# ``PATH`` holds nothing, so Docling finds no office suite to start.
CHILD_ENVIRONMENT = {
    "PATH": "/nonexistent",
    "HOME": "/tmp",
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "PYTHONHASHSEED": "0",
    "LC_ALL": "C.UTF-8",
    "OPENBLAS_NUM_THREADS": "1",
    "OMP_NUM_THREADS": "1",
}
_CHUNK = 1024 * 1024


async def receive_answer(child: Process) -> bytes | None:
    """The child's stdout, or ``None`` when it passes the bound."""
    assert child.stdout is not None
    chunks: list[bytes] = []
    size = 0
    while chunk := await child.stdout.read(_CHUNK):
        size += len(chunk)
        if size > MAX_OUTPUT_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def end_child(child: Process) -> None:
    """Kill the child's process group, whatever of it still runs, and wait for the child, whatever
    cancels the caller meanwhile."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(child.pid, signal.SIGKILL)
    assert child.stdin is not None
    child.stdin.close()
    waiting = asyncio.ensure_future(child.wait())
    cancelled = False
    while not waiting.done():
        try:
            await asyncio.shield(waiting)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


async def start_child(command: tuple[str, ...], essence: str, user: int | None = None) -> Process:
    """The parser child, waiting for the content on its stdin. ``user``: the user and group it
    runs as, which only a parent that may change them can give."""
    return await asyncio.create_subprocess_exec(
        *command,
        essence,
        stdin=PIPE,
        stdout=PIPE,
        stderr=DEVNULL,
        env=CHILD_ENVIRONMENT,
        start_new_session=True,  # a group of its own, so ``end_child`` can kill all of it
        user=user,
        group=user,
        extra_groups=None if user is None else [],
    )
