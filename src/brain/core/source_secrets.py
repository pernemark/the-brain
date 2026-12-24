"""Storing the credentials the operator enters in the console (``docs/work/M13-2.md``).

One file per field, ``ui.<source id>.<field>`` in ``BRAIN_SOURCE_SECRETS_DIR``
(``source_secret_names_policy``). Storing a value lets nobody read it: the engine's reader
(``secret_refs.file_secret_reader``) reads it for that source only, and only while the operator's
binding of the current configuration holds the name (``secret_binding_policy``). A new value under
a bound name is read by the next job without a new binding.

This module decides nothing about who may call it (an architecture rule keeps it to
``brain.operations`` and ``brain.testing``) and does not read the catalog: the caller holds the
source row's lock, so no two calls for one source overlap. Every function does blocking file
operations: an async caller runs it in a thread.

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
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from uuid import UUID

from brain.config import Settings
from brain.core.catalog.errors import InvalidInput
from brain.core.secret_binding_policy import MAX_BOUND_NAMES
from brain.core.secret_refs import MAX_SECRET_BYTES, Secret
from brain.core.source_secret_dir import SourceSecretsUnavailable, open_source_secrets
from brain.core.source_secret_names_policy import (
    RESERVED_PREFIX,
    belongs_to,
    field_of,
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
FAILED = "the source secrets directory could not be read or changed"


def _run[T](settings: Settings, action: Callable[[int], T]) -> T:
    """``action`` on the open directory; an operating system error becomes fixed text."""
    try:
        with open_source_secrets(settings) as directory:
            return action(directory)
    except OSError:
        pass
    raise SourceSecretsUnavailable(FAILED)  # outside the handler: the caught error names a file


def _check_source_id(source_id: object) -> None:
    if type(source_id) is not UUID:
        raise InvalidInput("the source id must be a UUID")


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


def put_in_place(settings: Settings, written: Written, still: Callable[[], bool] = _always) -> bool:
    """Rename the temporary file over the name of its field. ``still`` is asked in this thread,
    directly before the rename: when it says no, nothing is done and the result is False. A call
    that raises or gives False leaves the temporary file, if there is one, to :func:`drop`."""

    def action(directory: int) -> bool:
        if not still():
            return False
        os.rename(written.temporary, written.name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
        return True

    if not _run(settings, action):
        return False
    fields = {"source_id": str(written.source_id), "stored": written.stored}
    logger.info("source credential stored", extra={"fields": fields})
    return True


def drop(settings: Settings, written: Written) -> None:
    """Remove the temporary file; no error when there is none."""

    def action(directory: int) -> None:
        with suppress(FileNotFoundError):
            os.unlink(written.temporary, dir_fd=directory)

    _run(settings, action)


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
    _check_source_id(source_id)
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

    written = _run(settings, action)
    if in_place:
        try:
            put_in_place(settings, written)
        except BaseException:
            with suppress(SourceSecretsUnavailable):
                drop(settings, written)
            raise
    return written


@dataclass(frozen=True, repr=False)
class Held:
    """What the directory holds for one source. ``fields``: the fields with a regular file (a
    symlink or any other kind of file is not one, and the reader refuses it too). ``left``: true
    when it has any entry that :func:`delete_all` would try to remove, of whatever kind, a
    temporary file of a crash included."""

    fields: frozenset[str]
    left: bool

    def __repr__(self) -> str:
        return "<Held>"


def _source_of(entry: str, wanted: Mapping[str, UUID]) -> UUID | None:
    """The one of ``wanted`` (by the hex form of its id) that ``entry`` may be of: the id has a
    fixed place in both forms of a name. It keeps one listing for many sources linear; the rule
    itself stays ``field_of`` and ``is_temporary_of``."""
    start = len(RESERVED_PREFIX)
    return wanted.get(entry.removeprefix(".")[start : start + 32])


def held(settings: Settings, source_ids: Iterable[UUID]) -> dict[UUID, Held]:
    """What the directory holds for each of ``source_ids``, from one listing of it. Raises when
    the directory is not configured or not readable, so no ``fields`` means that no credential of
    the source can be read; a temporary file with a value in it can be left, as ``left`` tells."""
    ids = list(source_ids)
    for source_id in ids:
        _check_source_id(source_id)
    wanted = {source_id.hex: source_id for source_id in ids}

    def action(directory: int) -> dict[UUID, Held]:
        fields: dict[UUID, set[str]] = {source_id: set() for source_id in ids}
        left: set[UUID] = set()
        for entry in os.listdir(directory):
            source_id = _source_of(entry, wanted)
            if source_id is None:
                continue
            field = field_of(entry, source_id)
            if field is None:
                if is_temporary_of(entry, source_id):
                    left.add(source_id)
                continue
            with suppress(FileNotFoundError):  # removed since the listing
                status = os.stat(entry, dir_fd=directory, follow_symlinks=False)
                left.add(source_id)
                if stat.S_ISREG(status.st_mode):
                    fields[source_id].add(field)
        return {each: Held(frozenset(fields[each]), each in left) for each in ids}

    return _run(settings, action)


def stored_fields(settings: Settings, source_id: UUID) -> frozenset[str]:
    """``Held.fields`` of one source. Raises as :func:`held` does."""
    return held(settings, [source_id])[source_id].fields


def delete_all(settings: Settings, source_id: UUID) -> int:
    """Remove every credential of the source, and every temporary file of it that a crash left;
    the number of files removed. It tries all of them even when one fails, and then raises
    :class:`SourceSecretsUnavailable`: a second call finishes the work. No other file is touched.
    """
    _check_source_id(source_id)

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

    removed, left = _run(settings, action)
    if left:
        raise SourceSecretsUnavailable(FAILED)
    return removed
