"""The archive of one repository's current files (``docs/work/M08-5.md`` decision 2).

Which files that are is decided by one set of rules, shared by the archive and by the walk that
says whether an archive already made is still the right one (``docs/work/M08-15.md`` decision 2).

A file's content is read from the mirror by the blob id of its revision, never by a path, branch or
commit, so what is indexed is exactly what the catalog says is current. The same files give the
same bytes.

The archive starts with a fixed global header. The indexer decides from the first bytes whether a
file is a tar, zip or gzip archive, and without that header those bytes would be the first path:
a repository could then have its archive read as a zip file, with contents of its own choosing
under the paths of other files.
"""

from __future__ import annotations

import io
import tarfile
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence, Set
from typing import BinaryIO, Final
from uuid import UUID

from brain.core.connector_errors import MirrorFailed, ResponseTooLarge
from brain.core.git_mirror import Mirror
from brain.search import code_items_policy as items
from brain.search.code_items_policy import CodeFile

_HEADER: Final = {"comment": "brain code index"}
# The mirror has no such blob. Any other failure is the mirror's, and fails the job.
_ABSENT: Final = ("not_found", "bad_object")


async def _blob(mirror: Mirror, sha: str, max_bytes: int) -> bytes | None:
    """The blob, or ``None`` when the mirror lacks it or it is too large."""
    try:
        return await mirror.blob(sha, max_bytes=max_bytes)
    except ResponseTooLarge:
        return None
    except MirrorFailed as error:
        if error.reason not in _ABSENT:
            raise
        return None


async def _held[T](
    files: Sequence[CodeFile],
    max_bytes: int,
    read: Callable[[CodeFile], Awaitable[tuple[int, T] | None]],
) -> AsyncIterator[tuple[CodeFile, T]]:
    """Which of ``files``, in path order, an archive holds, each with what ``read`` gave beside
    the length of its content. A file over ``max_bytes`` or that ``read`` finds absent is left
    out, and the end is before the file that would take it over ``MAX_ARCHIVE_BYTES``; one of
    known size is not read to find that."""
    total = items.ARCHIVE_OVERHEAD
    for file in files:
        if file.size is not None:
            if file.size > max_bytes:
                continue
            if total + items.entry_bytes(file.name, file.size) > items.MAX_ARCHIVE_BYTES:
                return
        found = await read(file)
        if found is None:
            continue
        total += items.entry_bytes(file.name, found[0])
        if total > items.MAX_ARCHIVE_BYTES:
            return
        yield file, found[1]


async def write_archive(
    mirror: Mirror, files: Sequence[CodeFile], out: BinaryIO, max_bytes: int
) -> list[CodeFile]:
    """Write the tar archive of ``files``, which are in path order, to ``out``; the files it
    holds. A file over ``max_bytes`` or without a blob is left out, and the archive ends before
    the file that would take it over ``MAX_ARCHIVE_BYTES``."""

    async def read(file: CodeFile) -> tuple[int, bytes] | None:
        content = await _blob(mirror, file.blob_sha, max_bytes)
        return None if content is None else (len(content), content)

    kept: list[CodeFile] = []
    with tarfile.open(
        fileobj=out, mode="w", format=tarfile.PAX_FORMAT, pax_headers=_HEADER
    ) as archive:
        async for file, content in _held(files, max_bytes, read):
            entry = tarfile.TarInfo(file.name)  # a regular file, mode 0644, time 0, no owner
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
            archive.getmembers().clear()  # it would otherwise remember every entry
            kept.append(file)
    return kept


async def holds_exactly(
    mirror: Mirror,
    files: Sequence[CodeFile],
    snapshot: str,
    rows: Set[tuple[str, UUID, UUID]],
    max_bytes: int,
) -> bool:
    """Whether :func:`write_archive` of ``files`` would hold exactly the files of ``rows``, and so
    have the snapshot ``snapshot``. A file of ``rows`` whose size is known is taken as present,
    without a read; every other is read. The first file that differs ends the walk."""

    async def read(file: CodeFile) -> tuple[int, None] | None:
        if file.size is not None and file.row in rows:
            return file.size, None
        content = await _blob(mirror, file.blob_sha, max_bytes)
        return None if content is None else (len(content), None)

    listed = sorted(rows)  # by path, which is the order of ``files``
    kept: list[CodeFile] = []
    async for file, _ in _held(files, max_bytes, read):
        if len(kept) == len(listed) or file.row != listed[len(kept)]:
            return False
        kept.append(file)
    # A manifest that lost a row can match the walk while its snapshot holds one file more.
    return len(kept) == len(listed) and items.snapshot_id(kept) == snapshot
