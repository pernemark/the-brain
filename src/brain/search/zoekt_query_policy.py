"""Zoekt queries and repository names (``docs/work/M08-5.md`` decisions 3, 4 and 6). Pure.

A caller's text is only ever a literal. Zoekt unquotes a quoted string and then parses it as a
regular expression, so :func:`literal` first escapes what is special to a regular expression, then
what is special inside the quotes. The rest of a query is built here, from
source ids, repository names of our own form, and paths escaped in the same way.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Final
from uuid import UUID

from brain.search.code_selection_calc import Selection

MAX_QUERY_CHARS: Final = 512
SNAPSHOT: Final = r"[0-9a-f]{64}"
_UUID: Final = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
NAME: Final = re.compile(rf"brain-({_UUID})-(r[0-9]{{1,20}})")
_SNAPSHOT = re.compile(SNAPSHOT)
_SOURCE = re.compile(_UUID)
# What Go's ``regexp.QuoteMeta`` escapes.
_SPECIAL = re.compile(r"[\\.+*?()|\[\]{}^$]")


def repository_name(source_id: UUID, repo_key: str) -> str:
    """The Zoekt name of a repository of a source."""
    name = f"brain-{source_id}-{repo_key}"
    if NAME.fullmatch(name) is None:
        raise ValueError("a repository name is not valid")
    return name


def parse_name(name: object) -> tuple[UUID, str] | None:
    """The source and mirror key a Zoekt repository name names, or ``None``."""
    found = NAME.fullmatch(name) if type(name) is str else None
    return None if found is None else (UUID(found[1]), found[2])


def is_snapshot(value: object) -> bool:
    return type(value) is str and _SNAPSHOT.fullmatch(value) is not None


def accepts(text: object) -> bool:
    """Whether ``text`` can be searched for: 1 to 512 characters, no control character and no
    lone surrogate."""
    if type(text) is not str or not 1 <= len(text) <= MAX_QUERY_CHARS:
        return False
    return all(unicodedata.category(char) not in ("Cc", "Cs") for char in text)


def _escaped(text: str) -> str:
    return _SPECIAL.sub(r"\\\g<0>", text)


def _quoted(pattern: str) -> str:
    return '"' + pattern.replace("\\", "\\\\").replace('"', '\\"') + '"'


def literal(text: str) -> str:
    """The Zoekt atom that matches ``text`` itself."""
    return _quoted(_escaped(text))


def restriction(sources: Iterable[str]) -> str:
    """The atom that matches the repositories of ``sources``, canonical UUIDs, at least one."""
    names = list(sources)
    if not names or any(_SOURCE.fullmatch(name) is None for name in names):
        raise ValueError("a source id is not valid")
    return f"r:^brain-({'|'.join(names)})-r[0-9]+$"


def _repositories(names: Iterable[str]) -> str:
    """The atom that matches exactly the repositories ``names``, at least one."""
    found = sorted(names)
    if not found or any(NAME.fullmatch(name) is None for name in found):
        raise ValueError("a repository name is not valid")
    return f"r:^({'|'.join(found)})$"


def _files(paths: Iterable[str]) -> str:
    """The group that matches exactly the files ``paths``.

    ``\\A`` and ``\\z``, because Zoekt reads ``^`` and ``$`` as the ends of a line and a path may
    hold a newline. It is a group of its own, so that ``case:yes`` keeps the paths exact without
    changing how the text matches."""
    return f"(file:{_quoted(rf'\A(?:{"|".join(map(_escaped, paths))})\z')} case:yes)"


def names_query(text: str, selection: Selection) -> str:
    """The query for the files of ``selection``, which is not empty, that hold ``text``, which
    :func:`accepts`. ``type:filename`` makes Zoekt give their names and nothing of their
    content."""
    parts = [_repositories(selection.whole)] if selection.whole else []
    parts += [f"({_repositories([name])} {_files(paths)})" for name, paths in selection.included]
    parts += [f"({_repositories([name])} -{_files(paths)})" for name, paths in selection.excluded]
    if not parts:
        raise ValueError("a selection is empty")
    return f"type:filename {literal(text)} case:auto ({' or '.join(parts)})"


def lines_query(text: str, repository: str, path: str) -> str:
    """The query for the matches of ``text`` in the one file ``path`` of ``repository``."""
    return f"{literal(text)} case:auto {_files([path])} {_repositories([repository])}"
