"""``MirrorStore``: one source's bare Git mirrors (``docs/work/M05-7.md``; spec section 4, D7).

A connector reaches its source's store only as ``source.mirrors`` (re-exported by
``connector_api`` for annotations and ``isinstance``; architecture rule ``mirror-construct``
refuses building one under ``brain.connectors``). The core builds it: :func:`real_mirrors` for a
source with the source's own fetcher (``engine_source.source_for``), :func:`no_mirrors` when no
store is configured, and ``brain.testing.fake_git.local_mirrors`` in tests. Core-side readers
(``search``, ``api``, operations) use :func:`open_for_read`, which gives the read methods only.

- ``sync(key, url, *, branches, credential=None, require_related=False)``: ``git_sync``; with
  ``require_related`` a history unrelated to the key's previous heads is
  ``MirrorFailed("unrelated")`` (``git_ancestry``, ``docs/work/M05-9.md`` decision 5).
- ``open(key)``: a :class:`~brain.core.git_reads.Mirror` (``head``, ``synced``, ``history``,
  ``has_commit``,
  ``commit``, ``log``, ``tree``, ``changes``, ``blob``, ``read_path``), or None when there is no
  mirror.
- ``remove(key)``: deletes the mirror and its lock, under the lock. The files go in a thread, since
  a large mirror takes minutes; a cancellation waits until the thread has ended.
- ``keys()``: the keys of this source's mirrors, locks and temporaries (``Location.keys``).

:func:`store_for_purge` gives core-side callers (purge, indexing) a store that can ``keys``,
``open`` and ``remove`` but never ``sync``.

Arguments are checked before anything runs (``InvalidValue``, fixed text). Every other failure is
a fresh fixed-text error with one log record (``git_context.guarded``).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from brain.config import Settings
from brain.core import git_sync
from brain.core.connector_errors import InvalidValue, MirrorFailed
from brain.core.fetch_client import Fetcher
from brain.core.git_calls import RemoteSpec, Runner
from brain.core.git_context import Context, checked_binary, guarded
from brain.core.git_location import Location, ca_bundle, remove_tree
from brain.core.git_process import ProcessRunner
from brain.core.git_reads import Mirror
from brain.core.git_ref_policy import check_branches, check_key
from brain.core.git_remote import PinnedRemote, Remote

__all__ = [
    "Mirror",
    "MirrorStore",
    "no_mirrors",
    "open_for_read",
    "real_mirrors",
    "store_for_purge",
]


class MirrorStore:
    """The mirrors of one source. ``source_id`` is None only for the unconfigured store that
    ``Source`` replaces with its own id."""

    __slots__ = ("_context", "_source_id")

    def __init__(self, source_id: UUID | None, context: Context | None) -> None:
        if source_id is not None and type(source_id) is not UUID:
            raise TypeError("a MirrorStore is built for a source UUID")
        if context is not None and (type(context) is not Context or context.source_id != source_id):
            raise TypeError("a MirrorStore's context is built for its own source")
        self._source_id = source_id
        self._context = context

    @property
    def source_id(self) -> UUID | None:
        return self._source_id

    @property
    def available(self) -> bool:
        return self._context is not None

    def uses_fetcher(self, fetcher: Fetcher) -> bool:
        """True when this store pins through ``fetcher`` itself (or reaches no network host)."""
        if self._context is None:
            return True
        own = self._context.remote.fetcher
        return own is None or own is fetcher

    def __repr__(self) -> str:
        return f"<MirrorStore {self._source_id}>"

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("a MirrorStore cannot be pickled")

    async def sync(
        self,
        key: str,
        url: str,
        *,
        branches: list[str] | tuple[str, ...],
        credential: object = None,
        require_related: bool = False,
    ) -> dict[str, str | None]:
        check_key(key)
        check_branches(branches)
        if type(require_related) is not bool:
            raise InvalidValue("require_related must be a bool")
        context = self._ready()
        return await guarded(
            context,
            "sync",
            lambda: git_sync.sync(context, key, url, branches, credential, require_related),
        )

    async def open(self, key: str) -> Mirror | None:
        check_key(key)
        context = self._ready()
        return await guarded(context, "open", lambda: _open(context, key))

    async def remove(self, key: str) -> None:
        check_key(key)
        context = self._ready()
        await guarded(context, "remove", lambda: _remove(context, key))

    async def keys(self) -> tuple[str, ...]:
        context = self._ready()
        return await guarded(context, "keys", lambda: _keys(context))

    def _ready(self) -> Context:
        if self._context is None:
            raise MirrorFailed("unavailable")
        return self._context


async def _open(context: Context, key: str) -> Mirror | None:
    await checked_binary(context)
    location = context.location
    if not location.exists(key):
        return None
    return Mirror(context, location.mirror(key))


async def _keys(context: Context) -> tuple[str, ...]:
    return context.location.keys()


async def _remove(context: Context, key: str) -> None:
    location = context.location
    async with location.lock(key, context.lock_timeout):
        await _to_its_end(lambda: _delete(location, key))


def _delete(location: Location, key: str) -> None:
    location.clean(key)
    if location.exists(key):
        remove_tree(location.mirror(key))
    with contextlib.suppress(FileNotFoundError):
        os.unlink(location.lock_path(key))


async def _to_its_end(work: Callable[[], None]) -> None:
    """``work`` in a thread. Whoever is cancelled meanwhile, however often, goes on only when the
    thread has ended: what the caller holds is not free while files still go."""
    # A plain future, not a task: a loop that shuts down cancels its tasks, and this must not end.
    running = asyncio.get_running_loop().run_in_executor(None, work)
    cancelled: asyncio.CancelledError | None = None
    while not running.done():
        try:
            await asyncio.wait({running})  # cancelling this wait leaves `running` alone
        except asyncio.CancelledError as error:
            cancelled = error
    failure = running.exception()  # retrieved also when the caller gets the cancellation
    if cancelled is not None:
        raise cancelled
    if failure is not None:
        raise failure


def no_mirrors(source_id: UUID | None = None) -> MirrorStore:
    """A store whose every call raises ``MirrorFailed("unavailable")`` without touching the
    disk: the default of ``Source.mirrors``."""
    return MirrorStore(source_id, None)


def _context(settings: Settings, source_id: UUID, remote: Remote, runner: Runner) -> Context:
    root = settings.git_mirror_dir
    assert root is not None
    return Context(
        source_id=source_id,
        root=Path(os.path.realpath(root)),
        binary=settings.git_binary,
        timeout=settings.git_timeout_seconds,
        lock_timeout=settings.git_lock_timeout_seconds,
        max_bytes=settings.git_max_mirror_bytes,
        max_item_bytes=settings.max_item_bytes,
        runner=runner,
        remote=remote,
    )


@functools.cache
def _runner(max_processes: int) -> ProcessRunner:
    return ProcessRunner(max_processes)


def build_store(
    settings: Settings, source_id: UUID, remote: Remote, runner: Runner | None = None
) -> MirrorStore:
    """A store for ``source_id`` with ``remote`` (the core's, or a test transport), or the
    unavailable store when ``git_mirror_dir`` is unset."""
    if type(source_id) is not UUID:
        raise InvalidValue("a store is built for a source UUID")
    if settings.git_mirror_dir is None:
        return no_mirrors(source_id)
    chosen = runner if runner is not None else _runner(settings.git_max_processes)
    return MirrorStore(source_id, _context(settings, source_id, remote, chosen))


def real_mirrors(
    settings: Settings, source_id: UUID, fetcher: Fetcher, runner: Runner | None = None
) -> MirrorStore:
    """The store of one source, pinning through the source's own ``fetcher`` (``runner``: the
    process runner, replaced only by tests)."""
    root = settings.git_mirror_dir
    ca_file = settings.fetch_ca_file

    def bundle() -> Path:
        assert root is not None
        return ca_bundle(Path(os.path.realpath(root)), ca_file)

    return build_store(settings, source_id, PinnedRemote(fetcher, bundle), runner)


async def open_for_read(settings: Settings, source_id: UUID, key: str) -> Mirror | None:
    """The read methods of one mirror for core-side readers (no sync, no remove)."""
    if type(source_id) is not UUID:
        raise InvalidValue("a store is built for a source UUID")
    store = build_store(settings, source_id, _NoRemote())
    return await store.open(key)


def store_for_purge(settings: Settings, source_id: UUID) -> MirrorStore:
    """The store of one source for core-side purge and indexing: ``keys``, ``open`` and
    ``remove`` work, ``sync`` is ``MirrorFailed("unavailable")``."""
    if type(source_id) is not UUID:
        raise InvalidValue("a store is built for a source UUID")
    return build_store(settings, source_id, _NoRemote())


class _NoRemote:
    """The remote of a read-only store: it reaches nothing."""

    @property
    def fetcher(self) -> Fetcher | None:
        return None

    async def prepare(self, url: object, credential: object) -> RemoteSpec:
        raise MirrorFailed("unavailable")
