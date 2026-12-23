"""Zoekt queries and repository names (``docs/work/M08-5.md`` decisions 3, 4 and 6). Pure.

A caller's text is only ever a literal. Zoekt unquotes a quoted string and then parses it as a
regular expression, so :func:`literal` first escapes what is special to a regular expression, then
what is special inside the quotes. The rest of a query is built here from source ids alone.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Final
from uuid import UUID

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


def names_query(text: str, sources: Iterable[str]) -> str:
    """The query for the files that hold ``text``, which :func:`accepts`, in the repositories of
    ``sources``. ``type:filename`` makes Zoekt give their names and nothing of their content."""
    return f"type:filename {literal(text)} case:auto {restriction(sources)}"


def lines_query(text: str, repository: str, path: str) -> str:
    """The query for the matches of ``text`` in the one file ``path`` of ``repository``.

    ``\\A`` and ``\\z``, because Zoekt reads ``^`` and ``$`` as the ends of a line and a path may
    hold a newline. The file has its own group, so that ``case:yes`` keeps the path exact without
    changing how ``text`` matches."""
    if NAME.fullmatch(repository) is None:
        raise ValueError("a repository name is not valid")
    exact = _quoted(rf"\A{_escaped(path)}\z")
    return f"{literal(text)} case:auto (file:{exact} case:yes) r:^{repository}$"
