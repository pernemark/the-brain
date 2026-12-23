"""Identity, revisions and re-hashing (pure; ``docs/work/M04-6.md`` decisions 1, 2 and 5,
criteria 5 and 10; ``docs/work/M04-8.md`` decision 2).

- ``external_id``: ``fid:<n>``, ``n`` the decimal file id without leading zeros (decision 1).
- Revision: ``sha256:<64 hex>`` of exactly the bytes read in full within ``max_item_bytes``;
  otherwise the marker ``meta:<size>:<mtime_ns>:<ctime_ns>``, under which ``fetch`` never returns
  content, so one revision never names two contents (decision 5). A time alone is never a
  revision.
- Change keys are ``key_calc`` (M04-8 decision 4).
- Re-hash (M04-8 decision 2): on a full pass every file; otherwise a file the view does not hold
  live with a ``sha256:`` revision, or whose own ``ctime_ns`` or ``mtime_ns`` is at or after
  ``since`` (a content write moves both). The ancestor-``ctime`` rule of M04-6 is dropped: paths
  come from the walk and evidence is read on every pass.
- Reason codes of ``skipped`` entries (criterion 5): ASCII identifiers.
"""

from __future__ import annotations

import hashlib

from brain.connectors.files.backend import MAX_FILE_ID, Entry
from brain.core.connector_api import KnownItem

ID_PREFIX = "fid:"
SHA256_PREFIX = "sha256:"
META_PREFIX = "meta:"

HARD_LINK = "hard_link"
SYMLINK = "symlink"
SPECIAL_FILE = "special_file"
OTHER_FILESYSTEM = "other_filesystem"
UNREADABLE_DIRECTORY = "unreadable_directory"
TOO_DEEP = "too_deep"
DIRECTORY_TOO_LARGE = "directory_too_large"
LINK_TOO_LONG = "link_too_long"
REASONS = (
    HARD_LINK,
    SYMLINK,
    SPECIAL_FILE,
    OTHER_FILESYSTEM,
    UNREADABLE_DIRECTORY,
    TOO_DEEP,
    DIRECTORY_TOO_LARGE,
    LINK_TOO_LONG,
)


def external_id(file_id: int) -> str:
    return f"{ID_PREFIX}{file_id}"


def file_id_of(value: object) -> int | None:
    """The file id of an ``external_id`` this connector wrote, else None (``fid:007`` too)."""
    if type(value) is not str or not value.startswith(ID_PREFIX):
        return None
    digits = value[len(ID_PREFIX) :]
    if not digits.isascii() or not digits.isdigit() or (digits[0] == "0" and digits != "0"):
        return None
    number = int(digits)
    return number if number <= MAX_FILE_ID else None


def sha256_revision(content: bytes) -> str:
    return SHA256_PREFIX + hashlib.sha256(content).hexdigest()


def meta_revision(entry: Entry) -> str:
    return f"{META_PREFIX}{entry.size}:{entry.mtime_ns}:{entry.ctime_ns}"


def file_reason(entry: Entry) -> str | None:
    """None for an eligible file, else the reason code its entry is listed ``skipped`` with."""
    if entry.kind == "symlink":
        return SYMLINK
    if entry.kind == "special":
        return SPECIAL_FILE
    if not entry.same_volume:
        return OTHER_FILESYSTEM
    if entry.kind == "file" and entry.links != 1:
        return HARD_LINK
    return None


def needs_hash(since: int | None, entry: Entry, known: KnownItem | None) -> bool:
    """Whether the file is read again for its revision, rather than taking the view's."""
    if since is None or known is None or known.deleted:
        return True
    revision = known.source_revision
    if revision is None or not revision.startswith(SHA256_PREFIX):
        return True
    return entry.ctime_ns >= since or entry.mtime_ns >= since
