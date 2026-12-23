"""Media types of files and the commit view (``docs/work/M05-4.md`` decision 10). Pure: no I/O.

A file's media type comes from a fixed table by extension, matched exactly as written in the
table (lower case; nothing is case-folded, so ``README.MD`` falls through): ``.md`` and
``.markdown`` ``text/markdown``; ``.html`` and ``.htm`` ``text/html``; ``.pdf``
``application/pdf``; ``.docx``, ``.pptx`` and ``.xlsx`` their OOXML types. Otherwise it is
``text/plain; charset=utf-8`` when the content decodes as strict UTF-8 with no NUL, else
``application/octet-stream``.

The commit view (``text/plain; charset=utf-8``): the lines ``Commit: <sha>``, ``Parents:`` and
the parent SHAs, ``Author: <name>``, ``Committer: <name>`` and ``Date: <committed_at>`` (ISO 8601,
UTC, ``Z``); a blank line and the message (trailing line breaks dropped); then, when the file list
is given, a blank line, ``Changed files:``, at most :data:`MAX_LISTED_FILES` escaped paths and
``and <n> more`` when there are more. Names and the message are decoded as UTF-8 with
``errors="replace"`` and NUL is dropped; the view is cut at a character boundary to the limit.
Repository content is data: nothing in it is followed.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.connectors.github.git_path_policy import escape
from brain.core.connector_api import CommitInfo

TEXT = "text/plain; charset=utf-8"
BINARY = "application/octet-stream"
MAX_LISTED_FILES = 1000
TABLE = {
    b"md": "text/markdown",
    b"markdown": "text/markdown",
    b"html": "text/html",
    b"htm": "text/html",
    b"pdf": "application/pdf",
    b"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    b"pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    b"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def media_type(path: bytes, content: bytes) -> str:
    """The media type of the file at ``path`` holding ``content`` (module docstring)."""
    last = path.rsplit(b"/", 1)[-1]
    stem, dot, extension = last.rpartition(b".")
    if dot and stem and extension in TABLE:
        return TABLE[extension]
    if b"\x00" in content:
        return BINARY
    try:
        content.decode("utf-8", "strict")
    except UnicodeDecodeError:
        return BINARY
    return TEXT


def _text(data: bytes) -> str:
    return data.decode("utf-8", "replace").replace("\x00", "")


def cut(data: bytes, limit: int) -> bytes:
    """``data`` (valid UTF-8) cut to at most ``limit`` bytes at a character boundary."""
    if len(data) <= limit:
        return data
    return data[:limit].decode("utf-8", "ignore").encode("utf-8")


def commit_view(info: CommitInfo, files: Sequence[bytes] | None, limit: int) -> bytes:
    """The commit view (module docstring), at most ``limit`` bytes of UTF-8."""
    lines = [
        f"Commit: {info.sha}",
        "Parents:" + "".join(f" {parent}" for parent in info.parents),
        f"Author: {_text(info.author_name)}",
        f"Committer: {_text(info.committer_name)}",
        f"Date: {info.committed_at.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "",
        _text(info.message).rstrip("\n"),
    ]
    if files is not None:
        lines += ["", "Changed files:"]
        lines += [escape(path) for path in files[:MAX_LISTED_FILES]]
        if len(files) > MAX_LISTED_FILES:
            lines.append(f"and {len(files) - MAX_LISTED_FILES} more")
    return cut("\n".join(lines).encode("utf-8"), limit)
