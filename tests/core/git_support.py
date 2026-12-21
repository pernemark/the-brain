"""Helpers for the Git mirror store's tests (M05-7). Synthetic data only: hosts under ``.test``.

- :func:`need_git`: every Git-backed test needs ``git`` 2.37 or later at ``/usr/bin/git``;
  without it the test skips locally and fails with ``CI=true``.
- :func:`pinned` builds the real store of :data:`SOURCE` around a real :class:`Fetcher` (the real
  policy and transport, a fake resolver that answers the ``.test`` names with ``127.0.0.1``, and an
  allow-list entry for the loopback server's port), as ``engine_source`` does.
- :class:`RecordingRunner` wraps the real runner (or answers itself) and records every call.
"""

from __future__ import annotations

import re
import ssl
import subprocess
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import trustme

from brain.config import Settings
from brain.core.fetch_client import Fetcher
from brain.core.fetch_settings import for_source
from brain.core.fetch_transport import HttpTransport
from brain.core.git_calls import GitCall, GitResult, Runner
from brain.core.git_mirror import MirrorStore, real_mirrors
from brain.core.git_process import ProcessRunner
from brain.testing import services
from brain.testing.fake_fetch import FakeResolver

SOURCE = UUID("00000000-0000-4000-8000-0000000000c1")
OTHER_SOURCE = UUID("00000000-0000-4000-8000-0000000000c2")
GIT = Path("/usr/bin/git")
HOST = "git.test"


def git_version() -> tuple[int, ...] | None:
    try:
        out = subprocess.run(
            [str(GIT), "version"], capture_output=True, check=True, env={"PATH": "/usr/bin:/bin"}
        ).stdout.decode()
    except (OSError, subprocess.CalledProcessError):
        return None
    match = re.match(r"git version (\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(part) for part in match.groups()) if match else None


def need_git() -> None:
    """Skip (locally) or fail (``CI=true``) without ``git`` 2.37 or later."""
    version = git_version()
    if version is not None and version >= (2, 37, 0):
        return
    message = "git 2.37 or later is needed at /usr/bin/git (docs/developer-commands.md)"
    if services.in_ci():
        pytest.fail(message, pytrace=False)
    pytest.skip(message)


@pytest.fixture
def git() -> None:
    need_git()


@pytest.fixture(scope="session")
def ca() -> trustme.CA:
    return trustme.CA()


def server_tls(ca: trustme.CA, name: str = HOST) -> ssl.SSLContext:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert(name).configure_cert(context)
    return context


def ca_file(ca: trustme.CA, directory: Path) -> Path:
    path = directory / "test-ca.pem"
    ca.cert_pem.write_to_path(str(path))
    return path


def entry(
    host: str, port: int, *, source: UUID = SOURCE, plain_http_credentials: bool = False
) -> dict[str, Any]:
    return {
        "sources": [str(source)],
        "host": host,
        "ports": [port],
        "networks": ["127.0.0.1/32"],
        "plain_http_credentials": plain_http_credentials,
    }


@dataclass
class Pinned:
    store: MirrorStore
    fetcher: Fetcher
    resolver: FakeResolver
    settings: Settings
    root: Path


def settings_for(root: Path, **overrides: Any) -> Settings:
    return Settings.model_validate({"git_mirror_dir": str(root), **overrides})


def pinned(
    root: Path,
    *,
    allow: list[dict[str, Any]] | None = None,
    answers: dict[str, tuple[str, ...]] | None = None,
    source: UUID = SOURCE,
    ca_path: Path | None = None,
    runner: Runner | None = None,
    **overrides: Any,
) -> Pinned:
    configured = settings_for(root, fetch_allow=allow or [], fetch_ca_file=ca_path, **overrides)
    resolver = FakeResolver(answers if answers is not None else {HOST: ("127.0.0.1",)})
    fetcher = Fetcher(
        for_source(configured, source), resolver, HttpTransport(configured.fetch_ca_file)
    )
    return Pinned(
        real_mirrors(configured, source, fetcher, runner), fetcher, resolver, configured, root
    )


Answer = Callable[[GitCall], Awaitable[GitResult | None]]


@dataclass
class RecordingRunner:
    """Records every call; ``answer`` may replace the result (None: run it for real)."""

    inner: ProcessRunner = field(default_factory=lambda: ProcessRunner(4))
    calls: list[GitCall] = field(default_factory=list)
    answer: Answer | None = None

    async def run(self, call: GitCall) -> GitResult:
        self.calls.append(call)
        if self.answer is not None:
            result = await self.answer(call)
            if result is not None:
                return result
        return await self.inner.run(call)

    def subcommands(self) -> list[str]:
        return [subcommand(call) for call in self.calls]


def subcommand(call: GitCall) -> str:
    """The Git subcommand of ``call`` (the first argument after the options)."""
    argv = list(call.argv)[1:]
    position = 0
    while position < len(argv):
        item = argv[position]
        if item == "-c":
            position += 2
            continue
        if isinstance(item, str) and item.startswith("--git-dir="):
            position += 1
            continue
        return str(item)
    return ""


def files_under(root: Path) -> Iterator[Path]:
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            yield path
