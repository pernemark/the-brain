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
contract method then runs its ``smb_ops`` step in a worker thread, one at a time. A call cancelled
at any point, the connect of step 3 included, ends the socket, which ends the blocked request, tries
no further address, and waits for the thread and the library's receive thread to end before the
cancellation propagates. Only the opening of a TCP connection is not cut short: the call waits for
its own limit (``smb_limits.CONNECT_TIMEOUT_S``).

``now_ns`` is the server's clock: the negotiate response's ``SystemTime`` plus the platform's
monotonic time since. ``clock_margin_ns`` is :data:`CLOCK_MARGIN_NS` (5 seconds).
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from brain.connectors.files import (
    smb_env_policy,
    smb_facts,
    smb_names_policy,
    smb_ops,
    smb_paths,
    smb_wire,
)
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    Entry,
    FileRead,
    NtItemAccess,
)
from brain.connectors.files.errors import EnvironmentRefused, RootUnavailable
from brain.connectors.files.smb_config_policy import SmbConfig
from brain.connectors.files.smb_opening import Opening, settle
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
        self._facts: smb_facts.Facts | None = None  # the running group's (docs/work/M04-25.md)

    @property
    def clock_margin_ns(self) -> int:
        return CLOCK_MARGIN_NS

    @property
    def group_confirms(self) -> bool:
        return True  # ``smb_facts.Facts.confirm``: every directory is as before the file's read

    async def now_ns(self) -> int:
        return self._server_ns + time.monotonic_ns() - self._since

    async def _run[R](self, step: Callable[..., R], *args: object) -> R:
        async with self._lock:
            return await self._thread(_guarded, step, *args)

    async def _thread[R](self, call: Callable[..., R], *args: object) -> R:
        """``call(*args)`` in a worker thread; a cancellation ends the socket and waits for it."""
        running = asyncio.ensure_future(asyncio.to_thread(call, *args))
        running.add_done_callback(_retrieved)  # a cancelled caller never reads it
        try:
            return await asyncio.shield(running)
        except asyncio.CancelledError:
            self._wire.abort()
            await settle(running)
            raise

    async def list_directory(self, path: tuple[str, ...]) -> tuple[Entry, ...]:
        return await self._run(smb_ops.list_directory, self._paths, tuple(path))

    async def read_file(self, path: tuple[str, ...], file_id: int, max_bytes: int) -> FileRead:
        return await self._run(
            smb_ops.read_file, self._paths, tuple(path), file_id, max_bytes, self._facts
        )

    async def access(self, path: tuple[str, ...], file_id: int) -> NtItemAccess:
        return await self._run(smb_ops.access, self._paths, tuple(path), file_id, self._facts)

    async def root_access(self) -> NtItemAccess:
        return await self._run(smb_ops.root_access, self._paths)

    async def stat_path(self, path: tuple[str, ...]) -> Entry:
        return await self._run(smb_ops.stat_path, self._paths, tuple(path), self._facts)

    async def begin_group(self) -> None:
        self._facts = smb_facts.Facts(self._paths)

    async def end_group(self, confirm: bool = True) -> bool:
        facts, self._facts = self._facts, None  # dropped first, whatever the confirmation gives
        if facts is None or not confirm:
            return False
        return await self._run(facts.confirm)

    async def release(self) -> None:
        """Log off, close the socket and wait for the library's receive thread."""
        await self._thread(self._wire.release)

    async def release_now(self) -> None:
        """``release`` for a cancelled call: the socket is ended first, nothing is awaited from
        the server."""
        self._wire.abort()
        await settle(asyncio.ensure_future(asyncio.to_thread(self._wire.release)))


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
    opening: Opening, addresses: tuple[str, ...], config: SmbConfig, user: str, password: str
) -> SmbBackend | None:
    from brain.connectors.files import smb_transport  # only now: decision 19's import order

    for address in addresses:
        opened = smb_transport.connect(
            opening, address, config.port, config.share, user, password, config.domain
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
    opening = Opening()
    running = asyncio.ensure_future(
        asyncio.to_thread(_connect, opening, addresses, config, user, password)
    )
    running.add_done_callback(_retrieved)
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        opening.stop()
        await settle(running)
        opened = None if running.cancelled() or running.exception() else running.result()
        if opened is not None:  # the connect had just ended
            await opened.release_now()
        raise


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
    except asyncio.CancelledError:
        await backend.release_now()
        raise
    except BaseException:
        await backend.release()
        raise
    await backend.release()
