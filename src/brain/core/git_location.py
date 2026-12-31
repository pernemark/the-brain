"""Where mirrors live, and their locks, sizes and helper directories (``docs/work/M05-7.md`` 2, 9).

A mirror is ``<git_mirror_dir>/<source UUID>/<key>.git``; the path is built here from the
source's id and a checked key, never from a URL or a payload. Every directory on the way below
the root is checked with ``lstat``: a symlink, or anything but a directory, is
``MirrorFailed("storage")``. Temporary repositories (``.n-`` for a first clone, ``.q-`` for a
quarantine) are siblings of the mirror, on the same file system, and are removed on every exit
path and at the next sync of the key.

A ``git update-ref`` that was killed leaves its lock files in the mirror, and every later one that
moves such a ref ends in an error. :meth:`Location.unlock_refs` removes them
(``docs/work/M12-114.md`` decision 2). Its caller holds the mirror's lock, whose descriptor the
process that moves the refs inherits: whoever gets the lock finds no such file that is written.

The root holds the helper directories the ``git`` child uses: an empty ``HOME``, an empty
read-only hooks directory, a directory for trace files and the CA bundle (``.ca``), built once
per process from OpenSSL's default CA file and ``fetch_ca_file``.

:meth:`Location.keys` (``docs/work/M05-9.md`` decision 3) lists the keys of the source's own
directory: every name ``remove`` cleans (a mirror, a lock, a temporary). It never creates the
directory, never follows a symlink and scans at most :data:`MAX_KEYS` entries.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import functools
import hashlib
import os
import re
import secrets
import shutil
import stat
import time
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

from brain.core.connector_errors import MirrorFailed
from brain.core.fetch_transport import default_ca_file
from brain.core.git_ref_policy import key_ok

LOCK_POLL_SECONDS = 0.05
MAX_KEYS = 100_000
_TEMP = re.compile(r"\.([nq])-([a-z0-9][a-z0-9_-]{0,63})-([0-9a-f]{16})\.git")


def _storage() -> MirrorFailed:
    return MirrorFailed("storage")


def directory(path: Path, *, create: bool = False, mode: int = 0o700) -> Path:
    """``path`` as a real directory (not a symlink), created with ``mode`` if ``create``."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        found = None
    except OSError:
        raise _storage() from None
    if found is None and create:
        try:
            os.mkdir(path, mode)
            found = os.lstat(path)
        except FileExistsError:
            return directory(path)
        except OSError:
            raise _storage() from None
    if found is None or not stat.S_ISDIR(found.st_mode):
        raise _storage()
    return path


def remove_tree(path: Path) -> None:
    """Remove a directory this module made (never following a symlink; a symlink is unlinked)."""
    with contextlib.suppress(FileNotFoundError):
        if os.path.islink(path) or not os.path.isdir(path):
            os.unlink(path)
            return
        shutil.rmtree(path)


def tree_bytes(*paths: Path) -> int:
    """The bytes of every file under ``paths`` (symlinks not followed)."""
    total = 0
    for top in paths:
        for parent, _dirs, files in os.walk(top, followlinks=False):
            for name in files:
                with contextlib.suppress(OSError):
                    total += os.lstat(os.path.join(parent, name)).st_size
    return total


class Location:
    """The mirrors of one source under ``root``."""

    __slots__ = ("root", "source_dir")

    def __init__(self, root: Path, source_id: UUID) -> None:
        self.root = Path(os.path.realpath(root))
        self.source_dir = self.root / str(source_id)

    def __repr__(self) -> str:
        return "<Location>"

    def ready(self) -> Path:
        directory(self.root)
        return directory(self.source_dir, create=True)

    def mirror(self, key: str) -> Path:
        return self.source_dir / f"{key}.git"

    def exists(self, key: str) -> bool:
        """Whether the mirror of ``key`` exists (a directory); a symlink or a file is refused."""
        self.ready()
        try:
            found = os.lstat(self.mirror(key))
        except FileNotFoundError:
            return False
        except OSError:
            raise _storage() from None
        if not stat.S_ISDIR(found.st_mode):
            raise _storage()
        return True

    def keys(self) -> tuple[str, ...]:
        """The sorted keys of this source's mirrors, locks and temporaries; ``()`` when the
        source directory does not exist (it is not created)."""
        directory(self.root)
        if not os.path.lexists(self.source_dir):
            return ()
        directory(self.source_dir)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            fd = os.open(self.source_dir, flags)
        except FileNotFoundError:
            return ()
        except OSError:
            raise _storage() from None
        try:
            return _scan(fd)
        finally:
            os.close(fd)

    def temporary(self, kind: str, key: str) -> Path:
        return self.source_dir / f".{kind}-{key}-{secrets.token_hex(8)}.git"

    def clean(self, key: str) -> None:
        """Remove what an earlier sync of ``key`` left behind."""
        with contextlib.suppress(OSError):
            for name in os.listdir(self.source_dir):
                match = _TEMP.fullmatch(name)
                if match is not None and match.group(2) == key:
                    remove_tree(self.source_dir / name)

    def unlock_refs(self, key: str) -> None:
        """Remove the files that end in ``.lock`` under ``refs/`` of the mirror of ``key``, and
        its ``packed-refs.lock`` and ``HEAD.lock``. Only for the holder of the key's lock."""
        mirror = self.mirror(key)
        _remove_file(mirror / "packed-refs.lock")
        _remove_file(mirror / "HEAD.lock")
        refs = directory(mirror / "refs")
        for parent, _dirs, files in os.walk(refs, onerror=_unlistable, followlinks=False):
            for name in files:
                if name.endswith(".lock"):
                    _remove_file(Path(parent) / name)

    def lock_path(self, key: str) -> Path:
        return self.source_dir / f"{key}.lock"

    @contextlib.asynccontextmanager
    async def lock(self, key: str, timeout: float) -> AsyncIterator[int]:
        """An exclusive ``flock`` on ``<key>.lock``; ``MirrorFailed("busy")`` after ``timeout``.
        Gives the descriptor: a child that inherits it holds the lock until it has ended."""
        self.ready()
        path = self.lock_path(key)
        deadline = time.monotonic() + timeout
        while True:
            fd = _open_lock(path)
            if _try_lock(fd, path):
                break
            os.close(fd)
            if time.monotonic() >= deadline:
                raise MirrorFailed("busy")
            await asyncio.sleep(LOCK_POLL_SECONDS)
        try:
            yield fd
        finally:
            os.close(fd)


def _unlistable(error: OSError) -> None:
    raise _storage()


def _remove_file(path: Path) -> None:
    """Remove ``path`` if it is a file; a link, a directory or nothing there is left as it is."""
    try:
        if stat.S_ISREG(os.lstat(path).st_mode):
            os.unlink(path)
    except FileNotFoundError:
        return
    except OSError:
        raise _storage() from None


def _scan(fd: int) -> tuple[str, ...]:
    found: set[str] = set()
    with os.scandir(fd) as entries:
        for count, entry in enumerate(entries, start=1):
            if count > MAX_KEYS:
                raise MirrorFailed("too_many")
            key = _key_of(entry.name)
            if key is None:
                continue
            if key + ".git" == entry.name and not entry.is_dir(follow_symlinks=False):
                raise _storage()
            found.add(key)
    return tuple(sorted(found))


def _key_of(name: str) -> str | None:
    """The key a store file of this name belongs to, or None for any other name."""
    temporary = _TEMP.fullmatch(name)
    if temporary is not None:
        return temporary.group(2)
    for suffix in (".git", ".lock"):
        if name.endswith(suffix) and key_ok(name[: -len(suffix)]):
            return name[: -len(suffix)]
    return None


def _open_lock(path: Path) -> int:
    try:
        return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        raise _storage() from None


def _try_lock(fd: int, path: Path) -> bool:
    """Take the lock without waiting; False if it is held, or if the file was replaced (a
    ``remove`` unlinked it) between the open and the lock."""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    try:
        same = os.path.samestat(os.fstat(fd), os.lstat(path))
    except OSError:
        same = False
    return same


def helper_dirs(root: Path) -> tuple[Path, Path, Path]:
    """The child's empty ``HOME``, its empty read-only hooks directory and the trace directory."""
    real = directory(Path(os.path.realpath(root)))
    home = directory(real / ".home", create=True)
    hooks = directory(real / ".hooks", create=True, mode=0o500)
    tmp = directory(real / ".tmp", create=True)
    if os.listdir(home) or os.listdir(hooks):
        raise _storage()
    return home, hooks, tmp


@functools.cache
def ca_bundle(root: Path, ca_file: Path | None) -> Path:
    """The CA bundle for ``git`` under ``<root>/.ca/``: OpenSSL's default CA file and
    ``ca_file`` (PEM). Built once per process and arguments."""
    parts: list[bytes] = []
    try:
        for source in (default_ca_file(), ca_file):
            if source is not None:
                parts.append(source.read_bytes().rstrip(b"\n") + b"\n")
    except OSError:
        raise _storage() from None
    data = b"".join(parts)
    folder = directory(Path(os.path.realpath(root)) / ".ca", create=True)
    target = folder / f"bundle-{hashlib.sha256(data).hexdigest()[:16]}.pem"
    staging = folder / f".{secrets.token_hex(8)}.tmp"
    try:
        staging.write_bytes(data)
        os.replace(staging, target)
    except OSError:
        with contextlib.suppress(OSError):
            staging.unlink()
        raise _storage() from None
    return target
