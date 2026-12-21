"""Maven rules, pure: coordinates, property interpolation, versions and module paths (M09-4).

A POM is read alone (spec D11, M09-4 decision 2): a property defined in another file stays
unresolved. Nothing here reads a file, an environment variable or a system property.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable

MAX_DEPTH = 8
MAX_REPLACEMENTS = 64
MAX_VALUE_CHARS = 1024
MAX_PATH_CHARS = 1024
COORDINATE = re.compile(r"[A-Za-z0-9_.-]{1,255}")
PROPERTY_NAME = re.compile(r"[A-Za-z0-9_.-]{1,255}")
VERSION = re.compile(r"[\x21-\x7e]{1,255}")
_PATH_CHARS = re.compile(r"[\x20-\x7e]+")
_DRIVE = re.compile(r"[A-Za-z]:")

Lookup = Callable[[str], str | None]


class _Unresolved(Exception):
    """Internal: a value that cannot be resolved within the bounds."""


class _Budget:
    def __init__(self, lookup: Lookup) -> None:
        self.lookup = lookup
        self.replacements = 0

    def expand(self, value: str, depth: int, stack: tuple[str, ...]) -> str:
        out: list[str] = []
        size = 0
        position = 0
        while True:
            start = value.find("${", position)
            if start < 0:
                out.append(value[position:])
                break
            end = value.find("}", start)
            if end < 0:
                raise _Unresolved
            name = value[start + 2 : end]
            if PROPERTY_NAME.fullmatch(name) is None or name in stack or depth + 1 > MAX_DEPTH:
                raise _Unresolved
            self.replacements += 1
            if self.replacements > MAX_REPLACEMENTS:
                raise _Unresolved
            raw = self.lookup(name)
            if raw is None:
                raise _Unresolved
            out.append(value[position:start])
            out.append(self.expand(raw, depth + 1, (*stack, name)))
            position = end + 1
            size = sum(len(piece) for piece in out)
            if size > MAX_VALUE_CHARS:
                raise _Unresolved
        result = "".join(out)
        if len(result) > MAX_VALUE_CHARS:
            raise _Unresolved
        return result


def interpolate(value: str, lookup: Lookup) -> str | None:
    """``value`` with every ``${name}`` replaced from ``lookup`` (the raw text of a name, or
    ``None``), or ``None`` when a name is unknown or invalid, a definition is a cycle, the chain
    is over ``MAX_DEPTH`` levels, more than ``MAX_REPLACEMENTS`` replacements are needed, a
    ``${`` has no closing brace, or the result is over ``MAX_VALUE_CHARS`` characters."""
    try:
        return _Budget(lookup).expand(value, 0, ())
    except _Unresolved:
        return None


def coordinate(value: str | None) -> str | None:
    """``value`` when it is a valid ``groupId`` or ``artifactId``, else ``None``."""
    return value if value is not None and COORDINATE.fullmatch(value) is not None else None


def version_qualifier(value: str | None) -> str | None:
    """``value`` when it is 1 to 255 printable ASCII characters without whitespace and ``${``."""
    if value is None or "${" in value or VERSION.fullmatch(value) is None:
        return None
    return value


def valid_pom_path(path: object) -> bool:
    """A repository-relative path of a POM: ``/``-separated printable ASCII, no empty, ``.`` or
    ``..`` segment, no backslash, drive letter or colon, no segment of spaces or dots only."""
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


def module_path(pom_path: str, module: str) -> str | None:
    """The repository path of the POM a ``<module>`` names, or ``None`` when it is absolute,
    climbs above the repository root, or holds a backslash, an empty segment or a character the
    path rules refuse. ``pom_path`` must satisfy :func:`valid_pom_path`."""
    if not _segments_ok(module, allow_climb=True) or len(module) > MAX_PATH_CHARS:
        return None
    joined = posixpath.join(posixpath.dirname(pom_path), module)
    if not module.endswith(".xml"):
        joined += "/pom.xml"
    result = posixpath.normpath(joined)
    if result == ".." or result.startswith("../") or len(result) > MAX_PATH_CHARS:
        return None
    return result if valid_pom_path(result) else None
