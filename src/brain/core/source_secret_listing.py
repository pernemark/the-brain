"""What ``BRAIN_SOURCE_SECRETS_DIR`` holds for a source: the fields with a stored credential, since
when, and whether anything is left (``docs/work/M13-2.md``, ``docs/work/M13-6.md`` decision 14,
``docs/work/M13-41.md`` decision 1). No value is read here, and nothing is written; that is
``source_secrets``, which gives these functions too.

As that module, this one decides nothing about who may call it (the same architecture rule keeps it
to ``brain.operations`` and ``brain.testing``), and every function does blocking file operations.
All text is fixed: no error holds a name, a field or a path.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from uuid import UUID

from brain.config import Settings
from brain.core.catalog.errors import InvalidInput
from brain.core.source_secret_dir import SourceSecretsUnavailable, open_source_secrets
from brain.core.source_secret_names_policy import RESERVED_PREFIX, field_of, is_temporary_of

FAILED = "the source secrets directory could not be read or changed"


def in_directory[T](settings: Settings, action: Callable[[int], T]) -> T:
    """``action`` on the open directory; an operating system error becomes fixed text."""
    try:
        with open_source_secrets(settings) as directory:
            return action(directory)
    except OSError:
        pass
    raise SourceSecretsUnavailable(FAILED)  # outside the handler: the caught error names a file


def check_source_id(source_id: object) -> None:
    if type(source_id) is not UUID:
        raise InvalidInput("the source id must be a UUID")


@dataclass(frozen=True, repr=False)
class Held:
    """What the directory holds for one source. ``times``: each field with a regular file (a symlink
    or any other kind of file is not one, and the reader refuses it too), and the time of that file
    in nanoseconds, both from one look at it. A new value has a later time
    (``source_secrets.put_in_place``). ``left``: true
    when it has any entry that ``source_secrets.delete_all`` would try to remove, of whatever kind,
    a temporary file of a crash included."""

    times: Mapping[str, int]
    left: bool

    @property
    def fields(self) -> frozenset[str]:
        return frozenset(self.times)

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
        check_source_id(source_id)
    wanted = {source_id.hex: source_id for source_id in ids}

    def action(directory: int) -> dict[UUID, Held]:
        times: dict[UUID, dict[str, int]] = {source_id: {} for source_id in ids}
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
                    times[source_id][field] = status.st_mtime_ns
        return {each: Held(times[each], each in left) for each in ids}

    return in_directory(settings, action)


def stored_fields(settings: Settings, source_id: UUID) -> frozenset[str]:
    """``Held.fields`` of one source. Raises as :func:`held` does."""
    return held(settings, [source_id])[source_id].fields
