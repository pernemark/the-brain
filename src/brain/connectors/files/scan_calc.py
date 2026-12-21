"""Identity, revisions, change keys and candidates (pure; ``docs/work/M04-6.md`` decisions 1, 2,
5, 6 and 7, criteria 5 and 10).

- ``external_id``: ``fid:<n>``, ``n`` the decimal file id without leading zeros (decision 1).
- Revision: ``sha256:<64 hex>`` of exactly the bytes read in full within ``max_item_bytes``;
  otherwise the marker ``meta:<size>:<mtime_ns>:<ctime_ns>``, under which ``fetch`` never returns
  content, so one revision never names two contents (decision 5). A time alone is never a
  revision.
- Change key: ``fs1:`` and the SHA-256 of the length-prefixed (``external_id``, path, revision,
  ``ctime_ns``), never the kind: a re-reported unchanged file gives the same key (D8), any
  metadata change a new one (decision 6).
- Candidate: on a full pass every file; otherwise a file whose ``ctime_ns`` or ``mtime_ns``, or
  the ``ctime_ns`` of a directory between it and the root, is at or after ``since`` (decision 7).
- Reason codes of ``skipped`` entries (criterion 5): ASCII identifiers.

Every text built here passes ``connector_api.text_ok`` at ``MAX_KEY_BYTES``; one that does not is
None and the entry is left out (``docs/work/README.md`` "Connector items" rule 18).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

from brain.connectors.files.backend import MAX_FILE_ID, Entry
from brain.core import connector_api

ID_PREFIX = "fid:"
KEY_PREFIX = "fs1:"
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


def _key_text(value: str) -> str | None:
    return value if connector_api.text_ok(value, connector_api.MAX_KEY_BYTES) else None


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


def _framed(parts: Iterable[str]) -> bytes:
    out = bytearray()
    for part in parts:
        data = part.encode("utf-8")
        out += len(data).to_bytes(8, "big") + data
    return bytes(out)


def change_key(item_id: str, path: str, revision: str, ctime_ns: int) -> str | None:
    digest = hashlib.sha256(_framed((item_id, path, revision, str(ctime_ns)))).hexdigest()
    return _key_text(KEY_PREFIX + digest)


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


def is_candidate(since: int | None, entry: Entry, ancestor_ctimes: tuple[int, ...]) -> bool:
    if since is None:
        return True
    return (
        entry.ctime_ns >= since
        or entry.mtime_ns >= since
        or any(ctime >= since for ctime in ancestor_ctimes)
    )
