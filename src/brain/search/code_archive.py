"""The archive of one repository's current files (``docs/work/M08-5.md`` decision 2).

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
from collections.abc import Sequence
from typing import BinaryIO, Final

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


async def write_archive(
    mirror: Mirror, files: Sequence[CodeFile], out: BinaryIO, max_bytes: int
) -> list[CodeFile]:
    """Write the tar archive of ``files``, which are in path order, to ``out``; the files it
    holds. A file over ``max_bytes`` or without a blob is left out, and the archive ends before
    the file that would take it over ``MAX_ARCHIVE_BYTES``."""
    kept: list[CodeFile] = []
    total = items.ARCHIVE_OVERHEAD
    with tarfile.open(
        fileobj=out, mode="w", format=tarfile.PAX_FORMAT, pax_headers=_HEADER
    ) as archive:
        for file in files:
            if file.size is not None and file.size > max_bytes:
                continue
            content = await _blob(mirror, file.blob_sha, max_bytes)
            if content is None:
                continue
            total += items.entry_bytes(file.name, len(content))
            if total > items.MAX_ARCHIVE_BYTES:
                break
            entry = tarfile.TarInfo(file.name)  # a regular file, mode 0644, time 0, no owner
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
            archive.getmembers().clear()  # it would otherwise remember every entry
            kept.append(file)
    return kept
