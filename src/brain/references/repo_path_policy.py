"""Repository path rules, pure: valid paths and joins of a relative value (M09-4, M09-5).

Shared by the parsers of ``brain.references`` that read paths out of a file (a POM module, an
OpenAPI ``$ref``). Nothing here reads a file.
"""

from __future__ import annotations

import posixpath
import re

MAX_PATH_CHARS = 1024
_PATH_CHARS = re.compile(r"[\x20-\x7e]+")
_DRIVE = re.compile(r"[A-Za-z]:")


def valid_repo_path(path: object) -> bool:
    """A repository-relative path: ``/``-separated printable ASCII, no empty, ``.`` or ``..``
    segment, no backslash, drive letter or colon, no segment of spaces or dots only."""
    if type(path) is not str or not 1 <= len(path) <= MAX_PATH_CHARS:
        return False
    return _segments_ok(path, allow_climb=False)


def _segments_ok(path: str, *, allow_climb: bool) -> bool:
    if _PATH_CHARS.fullmatch(path) is None or "\\" in path or ":" in path:
        return False
    if path.startswith("/") or _DRIVE.match(path):
        return False
    for segment in path.split("/"):
        if segment == "" or (segment in (".", "..") and not allow_climb):
            return False
        if segment in (".", ".."):
            continue
        if segment.strip(" .") == "" or segment != segment.strip(" ") or segment.endswith("."):
            return False
    return True


def join_repo_path(base_path: str, relative: str) -> str | None:
    """``relative`` (climbing segments allowed) joined to the directory of ``base_path`` and
    normalised, or ``None`` when it is absolute, climbs above the root, is longer than
    ``MAX_PATH_CHARS`` or is not a valid repository path."""
    if not _segments_ok(relative, allow_climb=True):
        return None
    result = posixpath.normpath(posixpath.join(posixpath.dirname(base_path), relative))
    if result == ".." or result.startswith("../") or len(result) > MAX_PATH_CHARS:
        return None
    return result if valid_repo_path(result) else None
