"""The values of one ``git`` call (M05-7): where it runs, the remote, the call and its result.

Values, and the bounded reader of a child's output. Building an argument list or environment
and starting the process are ``brain.core.git_process``'s alone (decision 1).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

MAX_STDOUT = 1024 * 1024
Arg = str | bytes
_CHUNK = 64 * 1024


@dataclass(frozen=True, repr=False)
class Setup:
    """Where and how ``git`` runs: the binary, the empty home and hooks directories, the
    directory for trace files, the time-out and the file size limit."""

    binary: Path
    home: Path
    hooks: Path
    tmp: Path
    timeout: float
    max_bytes: int

    def __repr__(self) -> str:
        return "<git Setup>"


@dataclass(frozen=True, repr=False)
class RemoteSpec:
    """The remote as ``git`` is given it: the target argument, its ``-c`` options and the
    credential's environment variables (never in an argument). ``repr`` shows nothing."""

    target: str
    config: tuple[str, ...]
    env: Mapping[str, str] = field(default_factory=dict)

    def __repr__(self) -> str:
        return "<RemoteSpec>"


@dataclass(frozen=True, repr=False)
class GitCall:
    argv: tuple[Arg, ...]
    env: Mapping[str, str]
    cwd: Path
    timeout: float
    max_bytes: int
    stdin: bytes | None = None
    stdout_limit: int = MAX_STDOUT
    trace_dir: Path | None = None
    watch: Callable[[], bool] | None = None
    pass_fds: tuple[int, ...] = ()

    def __repr__(self) -> str:
        return "<GitCall>"


@dataclass(frozen=True, repr=False)
class GitResult:
    status: int
    stdout: bytes
    stdout_over: bool
    reason: tuple[str, str]
    trace: bytes | None = None
    too_large: bool = False

    def __repr__(self) -> str:
        return f"<GitResult {self.status}>"


class Runner(Protocol):
    async def run(self, call: GitCall) -> GitResult: ...


async def read_bounded(stream: asyncio.StreamReader | None, limit: int) -> tuple[bytes, bool]:
    """At most ``limit`` bytes of ``stream`` and whether there was more; reads to the end and
    discards the rest, so memory stays within ``limit`` plus one chunk."""
    kept, over = bytearray(), False
    if stream is None:
        return b"", False
    while chunk := await stream.read(_CHUNK):
        room = limit - len(kept)
        if room > 0:
            kept += chunk[:room]
        if len(chunk) > room:
            over = True
    return bytes(kept), over
