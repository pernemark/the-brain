"""The SMB backend's contract steps over checked handles (``docs/work/M04-20.md`` decisions 6
and 8); each blocks the calling thread and closes every handle it opened.

- ``list_directory`` checks the chain, lists ``FileIdBothDirectoryInformation`` pages until
  ``STATUS_NO_MORE_FILES`` (``.`` and ``..`` skipped, :class:`TooLarge` past
  ``MAX_DIRECTORY_ENTRIES``), takes each regular file's links and volume from a checked
  read-attributes open of it, then re-checks the chain; the page is discarded on any failure.
  A file listed under an alias (Samba mangles a name SMB cannot carry, so its handle reports
  another name) is ``special``.
  The listing handle is the one open that also asks for ``FILE_LIST_DIRECTORY``: a server
  refuses ``QUERY_DIRECTORY`` without it.
- ``read_file`` opens the file for attributes and checks it, then opens it again for
  ``FILE_READ_DATA`` and checks that handle again before the first read; it reads in requests of
  at most ``min(max_read_size, READ_CHUNK)`` and at most ``max_bytes + 1`` bytes, compares size
  and times before the read with those of a third checked open after it (a server may answer
  from the facts it took at open time), and re-checks the chain. The three opens and their checks
  are the same in a group and outside one.
- ``access`` and ``root_access`` read each node on its own checked handle: basic information,
  the descriptor (owner, group, DACL; never the SACL), basic information again. What moved during
  its read is ``Vanished``; a directory only when it moved in each of ``smb_facts.MAX_READS`` reads
  (``docs/work/M12-43.md``).
- ``stat_path`` lists the parent with the name as the pattern and keeps the exact match, so the
  entry is the one a listing gives, and never opens a link.
- In a group (``facts``, ``docs/work/M04-25.md``, ``docs/work/M12-71.md``) ``access``,
  ``stat_path`` and ``read_file`` take the directories above the file from ``smb_facts.Facts`` and
  leave the re-check to its confirmation; the file itself, and the listing of its parent, are
  opened and checked every time. The other steps never use it.
"""

from __future__ import annotations

from brain.connectors.files import backend as seam
from brain.connectors.files import smb_frame_policy as frames
from brain.connectors.files import smb_info_calc as info
from brain.connectors.files import smb_names_policy as names
from brain.connectors.files import smb_status_policy as statuses
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import (
    BackendFailure,
    Entry,
    FileRead,
    NtItemAccess,
    TooLarge,
    Unreadable,
    Vanished,
)
from brain.connectors.files.smb_facts import Facts, basic, node
from brain.connectors.files.smb_paths import (
    ATTRIBUTES,
    DESCRIBE,
    LIST,
    READ,
    Aliased,
    Paths,
    call,
    close_quietly,
)

SKIPPED = (".", "..")


def _pages(paths: Paths, handle: bytes, pattern: str) -> list[info.Listed]:
    listed: list[info.Listed] = []
    seen = 0  # with ``.`` and ``..``, so a server that repeats them does not go on without end
    first = True
    while True:
        buffer = call(paths.wire.query_directory, handle, pattern, first, w.DIRECTORY_PAGE)
        first = False
        if buffer is None:
            return listed
        page = info.directory(buffer, w.DIRECTORY_PAGE)
        if page is None:
            raise BackendFailure()
        seen += len(page)
        listed.extend(entry for entry in page if entry.name not in SKIPPED)
        limit = seam.MAX_DIRECTORY_ENTRIES
        if len(listed) > limit or seen > limit + len(SKIPPED):
            raise TooLarge()


def _listed(
    paths: Paths, below: tuple[str, ...], pattern: str, expect: int | None = None
) -> list[info.Listed]:
    handle = paths.open(below, "directory", LIST, expect)
    try:
        return _pages(paths, handle.handle, pattern)
    finally:
        close_quietly(paths.wire, handle.handle)


def _entry(paths: Paths, below: tuple[str, ...], listed: info.Listed) -> Entry | None:
    name = listed.name
    if name is None:
        raise BackendFailure()
    mtime = names.filetime_ns(listed.last_write)
    ctime = names.filetime_ns(listed.change)
    kind = names.kind(listed.attributes, names.component_ok(name))
    if mtime is None or ctime is None:
        kind = "special"
    links = 1
    if kind == "file":
        try:
            handle = paths.open((*below, name), "file", ATTRIBUTES, listed.file_id, True)
        except Aliased:
            handle = None  # listed under a name that is not its own: never opened for reading
        except Vanished:
            return None  # gone or changed since the listing: the next pass sees it
        except Unreadable:
            handle = None
        if handle is None:
            kind = "special"
        else:
            close_quietly(paths.wire, handle.handle)
            links = handle.links
    return Entry(
        name, kind, listed.file_id, listed.end_of_file, mtime or 0, ctime or 0, links, True
    )


def list_directory(paths: Paths, below: tuple[str, ...]) -> tuple[Entry, ...]:
    ids = paths.chain(below)
    listed = _listed(paths, below, "*")
    entries = [_entry(paths, below, item) for item in listed]
    paths.recheck(below, ids)
    return tuple(entry for entry in entries if entry is not None)


def _named(
    paths: Paths, parent: tuple[str, ...], name: str, expect: int | None = None
) -> Entry | None:
    matches = [item for item in _listed(paths, parent, name, expect) if item.name == name]
    if len(matches) != 1:
        raise Vanished()
    return _entry(paths, parent, matches[0])


def stat_path(paths: Paths, below: tuple[str, ...], facts: Facts | None = None) -> Entry:
    if not below or not all(names.component_ok(name) for name in below):
        raise Vanished()
    parent = below[:-1]
    if facts is not None:
        entry = _named(paths, parent, below[-1], facts.parent_id(parent))
    else:
        ids = paths.chain(parent)
        entry = _named(paths, parent, below[-1])
        paths.recheck(parent, ids)
    if entry is None:
        raise Vanished()
    return entry


def _standard(paths: Paths, handle: bytes) -> info.Standard:
    buffer = call(paths.wire.query_info, handle, w.INFO_FILE, w.FILE_STANDARD, w.SMALL_LIMIT)
    standard = info.standard(buffer)
    if standard is None:
        raise BackendFailure()
    return standard


def _content(paths: Paths, handle: bytes, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= max_bytes:
        length = frames.read_length(paths.wire.max_read_size, max_bytes + 1 - total)
        status: int | None = None
        try:
            data = paths.wire.read(handle, total, length)
        except w.WireStatus as error:
            status = error.status
            data = b""
        except w.WireFailure:
            status = -1
            data = b""
        if status == statuses.END_OF_FILE or (status is None and not data):
            break
        if status is not None:
            raise BackendFailure() if status == -1 else statuses.error(status)
        chunks.append(data)
        total += len(data)
    if total > max_bytes:
        raise TooLarge()
    return b"".join(chunks)


def read_file(
    paths: Paths, below: tuple[str, ...], file_id: int, max_bytes: int, facts: Facts | None = None
) -> FileRead:
    if not below:
        raise Vanished()
    parent = below[:-1]
    ids: list[int] | None = None
    if facts is not None:
        facts.parent_id(parent)
    else:
        ids = paths.chain(parent)
    close_quietly(paths.wire, paths.open(below, "file", ATTRIBUTES, file_id).handle)
    handle = paths.open(below, "file", READ, file_id)
    try:
        before, size = basic(paths, handle.handle), _standard(paths, handle.handle).end_of_file
        if size > max_bytes:
            raise TooLarge()
        content = _content(paths, handle.handle, max_bytes)
    finally:
        close_quietly(paths.wire, handle.handle)
    # A server may answer from the facts it took when the handle was opened (Samba does), so the
    # facts after the read come from a new checked handle.
    again = paths.open(below, "file", ATTRIBUTES, file_id)
    try:
        after, end = basic(paths, again.handle), _standard(paths, again.handle).end_of_file
    finally:
        close_quietly(paths.wire, again.handle)
    if before != after or size != end or len(content) != size:
        raise Vanished()  # changed during the read
    if ids is not None:
        paths.recheck(parent, ids)
    mtime, ctime = names.filetime_ns(after.last_write), names.filetime_ns(after.change)
    if mtime is None or ctime is None:
        raise Vanished()
    return FileRead(content, Entry(below[-1], "file", file_id, size, mtime, ctime, 1, True))


def access(
    paths: Paths, below: tuple[str, ...], file_id: int, facts: Facts | None = None
) -> NtItemAccess:
    if not below:
        raise Vanished()
    parent = below[:-1]
    if facts is not None:
        nodes = facts.nodes(parent)
    else:
        nodes = paths.walk(parent, DESCRIBE, lambda handle, kind: node(paths, handle, kind))
    handle = paths.open(below, "file", DESCRIBE, file_id)
    try:
        nodes.append(node(paths, handle, "file"))
    finally:
        close_quietly(paths.wire, handle.handle)
    if facts is None:
        paths.recheck(parent, [found.file_id for found in nodes[:-1]])
    return NtItemAccess(tuple(nodes))


def root_access(paths: Paths) -> NtItemAccess:
    nodes = paths.walk((), DESCRIBE, lambda handle, kind: node(paths, handle, kind))
    paths.recheck((), [found.file_id for found in nodes])
    return NtItemAccess(tuple(nodes))
