"""Zoekt queries and repository names (``docs/work/M08-5.md`` decisions 3, 4 and 6). Pure.

A caller's text is only ever a literal. Zoekt unquotes a quoted string and then parses it as a
regular expression, so :func:`literal` first escapes what is special to a regular expression, then
what is special inside the quotes. The rest of a query is built here, from
source ids, repository names of our own form, and paths escaped in the same way.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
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


def _repositories(names: Iterable[str]) -> str:
    """The atom that matches exactly the repositories ``names``, at least one."""
    found = sorted(names)
    if not found or any(NAME.fullmatch(name) is None for name in found):
        raise ValueError("a repository name is not valid")
    return f"r:^({'|'.join(found)})$"


def _branches(snapshots: Iterable[str]) -> str:
    """The atoms that match the shards of ``snapshots``. The indexer names a shard's branch after
    its snapshot, so an old shard beside a new one of the same repository is not read."""
    found = sorted(set(snapshots))
    if not all(map(is_snapshot, found)):
        raise ValueError("a snapshot is not valid")
    return " or ".join(f"branch:{snapshot}" for snapshot in found)


def list_query(names: Iterable[str]) -> str:
    """The query that lists the shards of exactly the repositories ``names``."""
    return _repositories(names)


def snapshot_list_query(asked: Mapping[str, str]) -> str:
    """The query that lists, of each repository ``asked`` by name, only the shards of its own
    snapshot. The pairs are kept: two repositories with the same files have the same snapshot."""
    pairs = " or ".join(
        f"({_repositories([name])} {_branches([snapshot])})"
        for name, snapshot in sorted(asked.items())
    )
    return f"{_repositories(asked)} ({pairs})"


def unknown_query(source: str, known: Iterable[str]) -> str:
    """The query that lists the shards of ``source`` beside the repositories ``known``."""
    names = list(known)
    beside = f" -{_repositories(names)}" if names else ""
    return f"{restriction([source])}{beside}"


def names_query(text: str, asked: Mapping[str, str]) -> str:
    """The query for the files that hold ``text``, which :func:`accepts`, in the repositories
    ``asked``, by name, each at its snapshot. ``type:filename`` makes Zoekt give their names and
    nothing of their content.

    The repositories stand outside the brackets of the type (M08-22 decision 1). A ``type:`` atom
    takes in all of the list it is written in and becomes the root of the query, and only for an
    ``r:`` atom that is a direct child of an ``and`` at the root does Zoekt leave the shards of all
    other repositories alone before it reads anything."""
    repositories = _repositories(asked)
    branches = _branches(asked.values())
    return f"{repositories} (type:filename {literal(text)} case:auto ({branches}))"


def lines_query(text: str, repository: str, snapshot: str, path: str) -> str:
    """The query for the matches of ``text`` in the one file ``path`` of ``repository``.

    ``\\A`` and ``\\z``, because Zoekt reads ``^`` and ``$`` as the ends of a line and a path may
    hold a newline. The path is in a group of its own, so that ``case:yes`` keeps it exact without
    changing how ``text`` matches."""
    exact = f"(file:{_quoted(rf'\A{_escaped(path)}\z')} case:yes)"
    return (
        f"{literal(text)} case:auto {exact} {_repositories([repository])} {_branches([snapshot])}"
    )
