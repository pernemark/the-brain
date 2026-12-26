"""Storing the credentials the operator enters in the console (``docs/work/M13-2.md``).

One file per field, ``ui.<source id>.<field>`` in ``BRAIN_SOURCE_SECRETS_DIR``
(``source_secret_names_policy``). Storing a value lets nobody read it: the engine's reader
(``secret_refs.file_secret_reader``) reads it for that source only, and only while the operator's
binding of the current configuration holds the name (``secret_binding_policy``). A new value under
a bound name is read by the next job without a new binding.

This module decides nothing about who may call it (an architecture rule keeps it to
``brain.operations`` and ``brain.testing``) and does not read the catalog: the caller holds the
source row's lock, so no two calls for one source overlap. Every function does blocking file
operations: an async caller runs it in a thread. What the directory holds is read by
``source_secret_listing``, whose functions this module gives too.

**Two steps** (``docs/work/M12-62.md`` decision 1). ``store`` writes and syncs a temporary file and
renames it. The console, which can lose its lock while a volume hangs, asks it for the first step
only, looks whether it still has the lock, and then calls ``put_in_place`` or ``drop``.

Every operation is relative to an open descriptor of the directory, and none follows a symlink in
it: ``store`` and ``delete_all`` replace or remove a link, never what it points to.

Errors: :class:`InvalidInput` for a wrong argument, :class:`SourceSecretsUnavailable` when the
directory is not configured, not usable or an operation failed. All text is fixed: no error, chained
error or log record holds a value, a name, a field or a path.
"""

from __future__ import annotations

import logging
import os
import secrets
import stat
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from uuid import UUID

from brain.config import Settings
from brain.core.catalog.errors import InvalidInput
from brain.core.secret_binding_policy import MAX_BOUND_NAMES
from brain.core.secret_refs import MAX_SECRET_BYTES, Secret
from brain.core.source_secret_dir import SourceSecretsUnavailable
from brain.core.source_secret_listing import (
    FAILED,
    Held,
    check_source_id,
    held,
    in_directory,
    stored_fields,
)
from brain.core.source_secret_names_policy import (
    belongs_to,
    is_field,
    is_temporary_of,
    source_secret_name,
    temporary_name,
)

__all__ = [
    "Held",
    "SourceSecretsUnavailable",
    "Written",
    "delete_all",
    "drop",
    "held",
    "put_in_place",
    "store",
    "stored_fields",
]

logger = logging.getLogger(__name__)

FILE_MODE = 0o640  # the console owns the file; the worker reads it through the group
LATER_NS = 2_000_000_000  # more than the coarsest step of a file system's times


def _checked_value(value: object) -> bytes:
    text = value.reveal() if type(value) is Secret else None
    if type(text) is not str:
        raise InvalidInput("the credential must be a secret text")
    data = None
    with suppress(UnicodeEncodeError):  # the error would carry the value
        data = text.encode("utf-8")
    if data is None or "\0" in text:
        raise InvalidInput("the credential is not valid text")
    if not text.strip():
        raise InvalidInput("the credential is empty")
    if len(data) > MAX_SECRET_BYTES:
        raise InvalidInput("the credential is too large")
    return data


def _write(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view) :]


def _write_temporary(directory: int, temporary: str, data: bytes) -> None:
    """Write ``temporary`` in full and sync it. Any failure removes it."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        try:
            os.fchmod(descriptor, FILE_MODE)  # not at creation: the umask would narrow it
            _write(descriptor, data)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary, dir_fd=directory)
        raise


@dataclass(frozen=True, repr=False)
class Written:
    """A value that is written and synced in its temporary file, which no reader reads.
    ``stored``: the fields the source holds once it is in place."""

    source_id: UUID
    temporary: str
    name: str
    stored: int

    def __repr__(self) -> str:
        return "<Written>"


def _always() -> bool:
    return True


def _time_of(directory: int, name: str) -> int | None:
    """The time of the regular file ``name`` in nanoseconds; None when there is none."""
    with suppress(FileNotFoundError):
        status = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if stat.S_ISREG(status.st_mode):
            return status.st_mtime_ns
    return None


def _later(directory: int, written: Written) -> int:
    """The time of the temporary file, moved on when it is not later than that of the file that it
    replaces: a volume can have coarse times, and a clock can be put back. A volume that keeps
    neither is an error, since nobody could tell the two values apart."""
    before = _time_of(directory, written.name)
    now = _time_of(directory, written.temporary)
    if now is not None and before is not None and now <= before:
        moved = before + LATER_NS
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
        descriptor = os.open(written.temporary, flags, dir_fd=directory)
        try:
            os.utime(descriptor, ns=(moved, moved))
            os.fsync(descriptor)  # the time too has to outlive a crash
        finally:
            os.close(descriptor)
        now = _time_of(directory, written.temporary)
        if now is not None and now <= before:
            raise OSError("the volume keeps no later time")
    if now is None:
        raise FileNotFoundError
    return now


def put_in_place(
    settings: Settings, written: Written, still: Callable[[], bool] = _always
) -> int | None:
    """Rename the temporary file over the name of its field, and give its time, which is later than
    that of the file it replaces (``docs/work/M13-41.md`` decision 2). ``still`` is asked in this
    thread, directly before the rename: when it says no, nothing is in place and the result is
    None. A call that raises or gives None leaves the temporary file, if there is one, to
    :func:`drop`."""

    def action(directory: int) -> int | None:
        time = _later(directory, written)
        if not still():
            return None
        os.rename(written.temporary, written.name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
        return time

    time = in_directory(settings, action)
    if time is None:
        return None
    fields = {"source_id": str(written.source_id), "stored": written.stored}
    logger.info("source credential stored", extra={"fields": fields})
    return time


def drop(settings: Settings, written: Written) -> None:
    """Remove the temporary file; no error when there is none."""

    def action(directory: int) -> None:
        with suppress(FileNotFoundError):
            os.unlink(written.temporary, dir_fd=directory)

    in_directory(settings, action)


def store(
    settings: Settings, source_id: UUID, field: str, value: Secret, in_place: bool = True
) -> Written:
    """Store ``value`` as ``field`` of the source, replacing any earlier value atomically: a
    reader sees the old value or the new one, never a part.

    The value is 1 to 65 536 bytes of UTF-8, not only whitespace and without NUL. As for every
    secret file, one trailing newline is not part of the value a reader gets. A source holds at
    most 64 fields; replacing one is always allowed. A refused or failed call keeps the old value,
    with one exception: when only the final flush of the directory fails, the call raises although
    the new value is already in place; storing it again is safe.

    With ``in_place`` false only the temporary file is written and synced: the caller ends the
    store with :func:`put_in_place` or :func:`drop`.
    """
    check_source_id(source_id)
    if not is_field(field):
        raise InvalidInput("the field of a source credential is not valid")
    data = _checked_value(value)
    name = source_secret_name(source_id, field)
    temporary = temporary_name(source_id, secrets.token_hex(16))

    def action(directory: int) -> Written:
        names = {entry for entry in os.listdir(directory) if belongs_to(entry, source_id)}
        if name not in names and len(names) >= MAX_BOUND_NAMES:
            raise InvalidInput("a source holds at most 64 credential fields")
        _write_temporary(directory, temporary, data)
        return Written(source_id, temporary, name, len(names | {name}))

    written = in_directory(settings, action)
    if in_place:
        try:
            put_in_place(settings, written)
        except BaseException:
            with suppress(SourceSecretsUnavailable):
                drop(settings, written)
            raise
    return written


def delete_all(settings: Settings, source_id: UUID) -> int:
    """Remove every credential of the source, and every temporary file of it that a crash left;
    the number of files removed. It tries all of them even when one fails, and then raises
    :class:`SourceSecretsUnavailable`: a second call finishes the work. No other file is touched.
    """
    check_source_id(source_id)

    def action(directory: int) -> tuple[int, int]:
        removed = left = 0
        for entry in os.listdir(directory):
            if not (belongs_to(entry, source_id) or is_temporary_of(entry, source_id)):
                continue
            try:
                os.unlink(entry, dir_fd=directory)
                removed += 1
            except FileNotFoundError:
                pass
            except OSError:
                left += 1
        fields = {"source_id": str(source_id), "removed": removed, "left": left}
        logger.log(  # before the flush, which can raise: these files are gone all the same
            logging.WARNING if left else logging.INFO,
            "source credentials removed",
            extra={"fields": fields},
        )
        os.fsync(directory)  # also when nothing was removed: an earlier call may have failed here
        return removed, left

    removed, left = in_directory(settings, action)
    if left:
        raise SourceSecretsUnavailable(FAILED)
    return removed
