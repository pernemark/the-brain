"""Parsers of Git's object output for the mirror store's reads (pure; ``docs/work/M05-7.md`` 8).

- :func:`commit_of`: a raw commit (``cat-file commit``) as :class:`CommitInfo`, the time in UTC
  from the committer's epoch seconds and explicit offset, never through a time zone database.
  E-mail addresses are dropped; names and the message are cut at 64 KiB.
- :func:`tree_entries`: ``ls-tree -z -l`` output, with exact kinds by mode.
- :func:`tree_changes`: ``diff-tree -r -z -M --raw --no-abbrev`` output.

``MAX_TREE_ENTRIES``, ``MAX_CHANGES`` and the path bound are read when a parser runs. Above any of
them the parser raises ``MirrorFailed("too_many")``; malformed output is ``MirrorFailed("git")``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from brain.core.connector_errors import MirrorFailed
from brain.core.git_ref_policy import MAX_PATH_BYTES
from brain.core.git_values import MAX_TEXT_BYTES, CommitInfo, Kind, Status, TreeChange, TreeEntry

MAX_TREE_ENTRIES = 1_000_000
MAX_CHANGES = 100_000

_SHA = rb"([0-9a-f]{40}|[0-9a-f]{64})"
_ENTRY = re.compile(rb"([0-7]{6}) (blob|tree|commit) " + _SHA + rb" +(-|[0-9]{1,20})\t(.+)", re.S)
_RAW = re.compile(rb":([0-7]{6}) ([0-7]{6}) " + _SHA + rb" " + _SHA + rb" ([AMDTR])([0-9]{0,3})")
_PERSON = re.compile(rb"(.*) <[^<>\n]*> ([0-9]{1,15}) ([+-])([0-9]{2})([0-9]{2})", re.S)
_HEADER = re.compile(rb"(tree|parent) " + _SHA)
_STATUS: dict[bytes, Status] = {
    b"A": "added",
    b"M": "modified",
    b"D": "deleted",
    b"R": "renamed",
    b"T": "type_changed",
}
_BLOB_MODES = (b"100644", b"100755", b"100664")


def _person(value: bytes) -> tuple[bytes, datetime]:
    match = _PERSON.fullmatch(value)
    if match is None:
        raise MirrorFailed("bad_object")
    name, seconds, sign, hours, minutes = match.groups()
    offset = timedelta(hours=int(hours), minutes=int(minutes))
    if offset > timedelta(hours=14):
        raise MirrorFailed("bad_object")
    # Epoch seconds are UTC; the offset only says where the clock was. Checked, then not needed.
    try:
        when = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=int(seconds))
    except OverflowError:
        raise MirrorFailed("bad_object") from None
    del sign
    return name[:MAX_TEXT_BYTES], when


def commit_of(sha: str, raw: bytes) -> CommitInfo:
    """The commit ``sha`` from its raw object bytes."""
    head, separator, message = raw.partition(b"\n\n")
    if not separator and not raw.endswith(b"\n"):
        raise MirrorFailed("bad_object")
    tree: str | None = None
    parents: list[str] = []
    author: bytes | None = None
    committer: tuple[bytes, datetime] | None = None
    for line in head.split(b"\n"):
        if line.startswith(b" "):
            continue  # a continuation line of a multi-line header (gpgsig, mergetag)
        name, _, value = line.partition(b" ")
        if name in (b"tree", b"parent"):
            match = _HEADER.fullmatch(line)
            if match is None or (name == b"tree" and tree is not None):
                raise MirrorFailed("bad_object")
            if name == b"tree":
                tree = match.group(2).decode("ascii")
            else:
                parents.append(match.group(2).decode("ascii"))
        elif name == b"author" and author is None:
            author = _person(value)[0]
        elif name == b"committer" and committer is None:
            committer = _person(value)
    if tree is None or author is None or committer is None:
        raise MirrorFailed("bad_object")
    return CommitInfo(
        sha=sha,
        parents=tuple(parents),
        tree=tree,
        committed_at=committer[1],
        message=message[:MAX_TEXT_BYTES],
        author_name=author,
        committer_name=committer[0],
    )


def _kind(mode: bytes, kind: bytes) -> Kind:
    if kind == b"blob" and mode in _BLOB_MODES:
        return "blob"
    if kind == b"blob" and mode == b"120000":
        return "symlink"
    if kind == b"commit" and mode == b"160000":
        return "submodule"
    raise MirrorFailed("bad_object")


def _records(output: bytes) -> list[bytes]:
    if not output:
        return []
    if not output.endswith(b"\x00"):
        raise MirrorFailed("git")
    return output[:-1].split(b"\x00")


def tree_entries(output: bytes) -> tuple[TreeEntry, ...]:
    """Entries of ``ls-tree -r -z -l`` output, at most ``MAX_TREE_ENTRIES`` (a tree record, which
    ``-r`` does not list, is skipped)."""
    entries: list[TreeEntry] = []
    for mode, kind, sha, size, path in entry_records(output):
        if kind == b"tree":
            continue
        resolved = _kind(mode, kind)
        if len(entries) >= MAX_TREE_ENTRIES:
            raise MirrorFailed("too_many")
        entries.append(
            TreeEntry(
                path=path,
                mode=mode.decode("ascii"),
                kind=resolved,
                sha=sha,
                size=int(size) if resolved == "blob" else None,
            )
        )
    return tuple(entries)


def entry_records(output: bytes) -> list[tuple[bytes, bytes, str, bytes, bytes]]:
    """(mode, type, sha, size, path) of each ``ls-tree -z -l`` record."""
    found: list[tuple[bytes, bytes, str, bytes, bytes]] = []
    for record in _records(output):
        match = _ENTRY.fullmatch(record)
        if match is None:
            raise MirrorFailed("git")
        mode, kind, sha, size, path = match.groups()
        if len(path) > MAX_PATH_BYTES:
            raise MirrorFailed("too_many")
        found.append((mode, kind, sha.decode("ascii"), size, path))
    return found


def _sha(value: bytes) -> str | None:
    text = value.decode("ascii")
    return None if text.strip("0") == "" else text


def tree_changes(output: bytes) -> tuple[TreeChange, ...]:
    """Changes of ``diff-tree -r -z -M --raw --no-abbrev`` output, at most ``MAX_CHANGES``."""
    records = _records(output)
    changes: list[TreeChange] = []
    position = 0
    while position < len(records):
        match = _RAW.fullmatch(records[position])
        if match is None:
            raise MirrorFailed("git")
        _old_mode, _new_mode, old_sha, new_sha, letter, _score = match.groups()
        status = _STATUS[letter]
        count = 2 if status == "renamed" else 1
        paths = records[position + 1 : position + 1 + count]
        position += 1 + count
        if len(paths) != count or any(not p or len(p) > MAX_PATH_BYTES for p in paths):
            if any(len(p) > MAX_PATH_BYTES for p in paths):
                raise MirrorFailed("too_many")
            raise MirrorFailed("git")
        if len(changes) >= MAX_CHANGES:
            raise MirrorFailed("too_many")
        old_path = None if status == "added" else paths[0]
        new_path = None if status == "deleted" else paths[-1]
        changes.append(TreeChange(status, old_path, new_path, _sha(old_sha), _sha(new_sha)))
    return tuple(changes)
