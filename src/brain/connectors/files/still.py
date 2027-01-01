"""``still_gives``: whether the share still gives files as they were read, for up to 50 of them on
one connection (``docs/work/M12-105.md`` decisions 1 to 4; the call of ``docs/work/M12-99.md``).

A yes says three things at once: the file at the ref's path, with the id in the ref's external id,
read now as ``read_file`` reads it, has the hash the ref's revision names. Times and sizes are never
taken instead of the content (``docs/work/M12-73.md`` decision 8: a client can set them, and a wrong
yes gives somebody a text that was taken out). At most one file's content is held.

* **A file over the limit** is listed with a revision of its metadata, and that is asked for too
  (``docs/work/M12-118.md`` decision 9): a yes if the file at the path has exactly that revision
  now, is still over the limit and opens for reading; none of its content is read.
* The files are read by directory, in groups (``groups.run``): the directories above them are read
  once and confirmed after the last file, and the yes of a try that was not confirmed is dropped
  before every file is read again with its whole chain. A group also ends with the file that
  reaches its byte budget, so one call can have several. The call opens one connection.
* **A file that fails** (gone, moved, unreadable, over the limit, another id, a path no listing
  holds) is not in the answer and decides nothing for the others. When a read failed, the share
  root is asked for once at the end; if that fails, or a confirmation does, the call ends in an
  error, which is a no for every ref.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial

from brain.connectors.files import config_policy, fetching, groups, permission_group, scan_calc
from brain.connectors.files.backend import BackendError, ShareBackend, TooLarge, open_backend
from brain.core.connector_api import ItemRef, Source


@dataclass(frozen=True)
class _File:
    external_id: str
    names: tuple[str, ...]
    file_id: int
    revision: str | None


@dataclass
class _Group:
    """What one try of a group gave; it counts only as ``groups.run`` returns it."""

    given: set[str] = field(default_factory=set)
    tried: int = 0
    failed: bool = False  # a read gave nothing


async def _over_limit(
    backend: ShareBackend, file: _File, max_bytes: int
) -> tuple[int, bool] | None:
    """For a revision made of the metadata: whether the file has it now and is over the limit. The
    read is asked for after the facts, and refuses the size before it reads any content."""
    try:
        entry = await backend.stat_path(file.names)
    except BackendError:
        return None
    if not (
        entry.kind == "file"
        and entry.file_id == file.file_id
        and scan_calc.file_reason(entry) is None
        and entry.size > max_bytes
        and scan_calc.meta_revision(entry) == file.revision
    ):
        return 0, False
    try:
        read = await backend.read_file(file.names, file.file_id, max_bytes)
    except TooLarge:
        return 0, True  # opened for reading, so the platform may read it
    except BackendError:
        return None
    return len(read.content), False


async def _read(backend: ShareBackend, file: _File, max_bytes: int) -> tuple[int, bool] | None:
    """The size of what was read and whether it is the ref's revision, or ``None`` when the read
    failed; the content itself is gone when this returns."""
    if file.revision is not None and file.revision.startswith(scan_calc.META_PREFIX):
        return await _over_limit(backend, file, max_bytes)
    try:
        read = await backend.read_file(file.names, file.file_id, max_bytes)
    except BackendError:
        return None
    return len(read.content), scan_calc.sha256_revision(read.content) == file.revision


async def _attempt(
    backend: ShareBackend, files: list[_File], max_bytes: int, byte_budget: int
) -> _Group:
    group, held = _Group(), 0
    for file in files:
        found = await _read(backend, file, max_bytes)
        group.tried += 1
        if found is None:
            group.failed = True
            continue
        size, same = found
        if same:
            group.given.add(file.external_id)
        held += size
        if held >= byte_budget:
            break
    return group


def _files(refs: tuple[ItemRef, ...]) -> list[_File]:
    files: list[_File] = []
    for ref in refs:
        parsed = fetching.raw_names(ref)
        if parsed is not None:
            files.append(_File(ref.external_id, parsed[1], parsed[2], ref.source_revision))
    return sorted(files, key=lambda file: (file.names[:-1], file.names[-1]))


async def still_gives(
    source: Source, refs: tuple[ItemRef, ...], byte_budget: int
) -> frozenset[str]:
    config_policy.parse(source.config)
    files = _files(refs)
    given: set[str] = set()
    if not files:
        return frozenset(given)
    limit = source.limits.max_item_bytes
    failed = False
    async with open_backend(source) as backend:
        start = 0
        while start < len(files):
            attempt = partial(_attempt, backend, files[start:], limit, byte_budget)
            group = await groups.run(backend, attempt)
            given |= group.given
            failed = failed or group.failed
            start += group.tried
        if failed:
            await permission_group.root_answers(backend)
    return frozenset(given)
