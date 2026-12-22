"""The SMB backend (``docs/work/M04-20.md`` decisions 5, 6, 8, 18 and 19).

:func:`open_smb` opens one connection, session and tree for one contract call and releases them
when the call leaves the backend, also on error and cancellation:

1. ``smb_env_policy`` over ``os.environ`` (before either library is imported or a socket opened),
   then both secrets, read with ``source.secret`` and non-empty; never cached or logged;
2. ``source.fetcher.pin(host, port)`` (a ``FetchRefused`` passes through unchanged);
3. in a worker thread, ``smb_transport`` (imported here, only now) connects to each pinned
   address literal in turn and runs decision 18's steps; the share root is opened and its
   reported name, name class and volume serial recorded (``smb_paths.record_root``).

Any failure of step 1's environment or secret checks or of step 3 is the connector's "root
unavailable" (fixed text; for the environment, ``EnvironmentRefused`` names the variable). Every
contract method then runs its ``smb_ops`` step in a worker thread, one at a time. A cancelled call
closes the socket, which ends the running step, and waits for the step and the library's receive
thread to end before the cancellation propagates.

``now_ns`` is the server's clock: the negotiate response's ``SystemTime`` plus the platform's
monotonic time since. ``clock_margin_ns`` is :data:`CLOCK_MARGIN_NS` (5 seconds).
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from brain.connectors.files import smb_env_policy, smb_names_policy, smb_ops, smb_paths, smb_wire
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    Entry,
    FileRead,
    NtItemAccess,
)
from brain.connectors.files.errors import EnvironmentRefused, RootUnavailable
from brain.connectors.files.smb_config_policy import SmbConfig
from brain.core.connector_api import SecretUnavailable, Source

CLOCK_MARGIN_NS = 5_000_000_000
EPOCH_FILETIME = smb_names_policy.EPOCH_FILETIME


class SmbBackend:
    def __init__(self, wire: smb_wire.Connected, paths: smb_paths.Paths, system_time: int) -> None:
        self._wire = wire
        self._paths = paths
        self._server_ns = (system_time - EPOCH_FILETIME) * 100
        self._since = time.monotonic_ns()
        self._lock = asyncio.Lock()
        self._running: asyncio.Future[Any] | None = None

    @property
    def clock_margin_ns(self) -> int:
        return CLOCK_MARGIN_NS

    async def now_ns(self) -> int:
        return self._server_ns + time.monotonic_ns() - self._since

    async def _run[R](self, step: Callable[..., R], *args: object) -> R:
        async with self._lock:
            running = asyncio.ensure_future(asyncio.to_thread(_guarded, step, *args))
            running.add_done_callback(_retrieved)  # a cancelled caller never reads it
            self._running = running
            result = await asyncio.shield(running)
            self._running = None
            return result

    async def list_directory(self, path: tuple[str, ...]) -> tuple[Entry, ...]:
        return await self._run(smb_ops.list_directory, self._paths, tuple(path))

    async def read_file(self, path: tuple[str, ...], file_id: int, max_bytes: int) -> FileRead:
        return await self._run(smb_ops.read_file, self._paths, tuple(path), file_id, max_bytes)

    async def access(self, path: tuple[str, ...], file_id: int) -> NtItemAccess:
        return await self._run(smb_ops.access, self._paths, tuple(path), file_id)

    async def root_access(self) -> NtItemAccess:
        return await self._run(smb_ops.root_access, self._paths)

    async def stat_path(self, path: tuple[str, ...]) -> Entry:
        return await self._run(smb_ops.stat_path, self._paths, tuple(path))

    async def release(self) -> None:
        """Close the socket (ending a running step), wait for that step, then release."""
        running = self._running
        if running is not None and not running.done():
            self._wire.abort()
            await asyncio.wait([running])
        await asyncio.to_thread(self._wire.release)

    def release_blocking(self) -> None:
        self._wire.release()


def _retrieved(finished: asyncio.Future[Any]) -> None:
    if not finished.cancelled():
        finished.exception()


def _guarded[R](step: Callable[..., R], *args: object) -> R:
    """``step(*args)``; anything but a backend error becomes :class:`BackendFailure`, unchained."""
    try:
        return step(*args)
    except BackendError:
        raise
    except Exception:
        pass
    raise BackendFailure()


def _secrets(source: Source, config: SmbConfig) -> tuple[str, str] | None:
    try:
        user = source.secret("username_ref").reveal()
        password = source.secret("password_ref").reveal()
    except SecretUnavailable:
        return None
    if not user or not password:
        return None
    return user, password


def _connect(
    addresses: tuple[str, ...], config: SmbConfig, user: str, password: str
) -> SmbBackend | None:
    from brain.connectors.files import smb_transport  # only now: decision 19's import order

    for address in addresses:
        opened = smb_transport.connect(
            address, config.port, config.share, user, password, config.domain
        )
        if opened is None:
            continue
        wire, system_time = opened
        try:
            root = smb_paths.record_root(wire, config.share_path)
        except BackendError:
            wire.release()
            return None
        return SmbBackend(wire, smb_paths.Paths(wire, root), system_time)
    return None


async def _open(
    addresses: tuple[str, ...], config: SmbConfig, user: str, password: str
) -> SmbBackend | None:
    opening = asyncio.ensure_future(asyncio.to_thread(_connect, addresses, config, user, password))
    try:
        return await asyncio.shield(opening)
    except asyncio.CancelledError:
        opening.add_done_callback(_release_opened)
        raise


def _release_opened(opening: asyncio.Future[SmbBackend | None]) -> None:
    if opening.cancelled() or opening.exception() is not None:
        return
    backend = opening.result()
    if backend is not None:
        threading.Thread(target=backend.release_blocking, daemon=True).start()


@asynccontextmanager
async def open_smb(source: Source, config: SmbConfig) -> AsyncIterator[SmbBackend]:
    refused = smb_env_policy.refusal(os.environ)
    if refused is not None:
        raise EnvironmentRefused(refused)
    secrets = _secrets(source, config)
    if secrets is None:
        raise RootUnavailable
    target = await source.fetcher.pin(config.host, config.port)
    addresses = tuple(str(address) for address in target.addresses)
    backend = await _open(addresses, config, *secrets)
    if backend is None:
        raise RootUnavailable
    try:
        yield backend
    finally:
        await asyncio.shield(backend.release())
