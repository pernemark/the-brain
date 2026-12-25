"""Which catalog items are code, and what their archive holds (``docs/work/M08-5.md`` 1 and 2).

Pure: no I/O. The Git file convention is that of the GitHub connector (``docs/work/M05-4.md``
decision 2): external id ``repo/<id>/file/<E(path)>`` and revision ``git:<blob sha>``. It is
copied, because search may not import a connector; ``tests/search/test_code_items_policy.py``
compares the two.

``E`` keeps ``[A-Za-z0-9._~-]`` and ``/``, writes every other byte as ``%`` and two upper-case hex
digits, and escapes every dot of a segment made only of dots. Anything that is not exactly this
form is no code file.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

CONNECTOR_TYPE: Final = "github"
MAX_INDEXED_FILE_BYTES: Final = 1_048_576
MAX_ARCHIVE_BYTES: Final = 1_073_741_824
MAX_REPOSITORY_ID: Final = 2**63 - 1

_BLOCK: Final = 512
# The global header, the end mark and the padding to a whole tar record.
ARCHIVE_OVERHEAD: Final = 2 * _BLOCK + 10_240
_ID = re.compile(r"repo/([1-9][0-9]{0,18})/file/([A-Za-z0-9._~%/-]+)")
_REVISION = re.compile(r"git:([0-9a-f]{40}|[0-9a-f]{64})")
_ESCAPED = re.compile(r"%([0-9A-F]{2})")
_BARE_PERCENT = re.compile(r"%(?![0-9A-F]{2})")
# An escaped path that is its own archive name: unreserved characters and slashes only, and in every
# segment one that is not a dot. ``E`` writes a segment of dots escaped, whatever their number.
_PLAIN = re.compile(r"\.*[A-Za-z0-9_~-][A-Za-z0-9._~-]*(?:/\.*[A-Za-z0-9_~-][A-Za-z0-9._~-]*)*")
_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")


@dataclass(frozen=True, slots=True, repr=False)
class CodeId:
    """What an external id and a revision name: the mirror key ``r<id>``, the path as bytes and
    escaped, and the blob."""

    repo_key: str
    path: bytes
    escaped: str
    blob_sha: str

    def __repr__(self) -> str:
        return "<CodeId>"


@dataclass(frozen=True, slots=True, repr=False)
class CodeFile:
    """A live file of one repository. ``size`` is that of its content when it is known."""

    escaped: str
    name: str
    blob_sha: str
    asset_id: UUID
    revision_id: UUID
    size: int | None

    def __repr__(self) -> str:
        return "<CodeFile>"

    @property
    def row(self) -> tuple[str, UUID, UUID]:
        """What a manifest says of this file."""
        return self.escaped, self.asset_id, self.revision_id


def _escape_segment(part: bytes) -> str:
    if part and not part.strip(b"."):
        return "%2E" * len(part)
    return "".join(chr(byte) if byte in _UNRESERVED else f"%{byte:02X}" for byte in part)


def escape(path: bytes) -> str:
    """``E(path)``."""
    return "/".join(_escape_segment(part) for part in path.split(b"/"))


def _unescape(text: str) -> bytes | None:
    if not text.isascii() or _BARE_PERCENT.search(text) is not None:
        return None
    return _ESCAPED.sub(lambda found: chr(int(found[1], 16)), text).encode("latin-1")


def code_id(connector_type: object, external_id: object, revision: object) -> CodeId | None:
    """The code file these name, or ``None``: another connector type, another form of id or
    revision, or a path that is not in canonical form."""
    if type(external_id) is not str or type(revision) is not str:
        return None
    named, blob = _ID.fullmatch(external_id), _REVISION.fullmatch(revision)
    if connector_type != CONNECTOR_TYPE or named is None or blob is None:
        return None
    if int(named[1]) > MAX_REPOSITORY_ID:
        return None
    path = _unescape(named[2])
    if path is None or escape(path) != named[2]:
        return None
    return CodeId(f"r{named[1]}", path, named[2], blob[1])


def archive_name(path: bytes) -> str | None:
    """The name of ``path`` in the archive, or ``None`` when it is left out: not UTF-8, a NUL, or
    an empty, ``.`` or ``..`` component (so also a leading ``/``)."""
    if b"\x00" in path or any(part in (b"", b".", b"..") for part in path.split(b"/")):
        return None
    try:
        return path.decode("utf-8")
    except UnicodeDecodeError:
        return None


def name_of(escaped: str) -> str | None:
    """The archive name of the file whose ``E(path)`` is ``escaped``, or ``None`` when there is
    none. One pattern answers for a path without an escape, which nearly every path is: a search
    asks this of every file it may read (M08-28 decision 2)."""
    if _PLAIN.fullmatch(escaped) is not None:
        return escaped
    path = _unescape(escaped)
    return None if path is None or escape(path) != escaped else archive_name(path)


def _padded(size: int) -> int:
    return -(-size // _BLOCK) * _BLOCK


def entry_bytes(name: str, size: int) -> int:
    """At least the bytes a file takes in the archive: its header, an extended header that holds
    its name, and its content, each in whole blocks."""
    return 2 * _BLOCK + _padded(len(name.encode("utf-8")) + 32) + _padded(size)


def in_order(files: Iterable[CodeFile]) -> list[CodeFile]:
    """``files`` in the byte order of ``E(path)``, which is ASCII."""
    return sorted(files, key=lambda file: file.escaped)


def snapshot_id(files: Iterable[CodeFile]) -> str:
    """The snapshot id of an archive of exactly ``files``, in this order."""
    digest = hashlib.sha256()
    for file in files:
        digest.update(f"{file.escaped} {file.blob_sha}\n".encode("ascii"))
    return digest.hexdigest()
