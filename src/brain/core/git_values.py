"""The values the Git mirror store's reads return (``docs/work/M05-7.md`` decision 8).

Exact frozen dataclasses. Each field is checked by exact type when built; ``repr`` and ``str``
show no path, message or name (an object id and a kind at most). Paths, messages and names are
raw ``bytes``: the connector applies its own text rules when it builds items from them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from brain.core.connector_errors import InvalidValue
from brain.core.git_ref_policy import sha_ok

MAX_TEXT_BYTES = 64 * 1024

Kind = Literal["blob", "symlink", "submodule"]
Status = Literal["added", "modified", "deleted", "renamed", "type_changed"]
KINDS: tuple[Kind, ...] = ("blob", "symlink", "submodule")
STATUSES: tuple[Status, ...] = ("added", "modified", "deleted", "renamed", "type_changed")


def _sha_or_none(value: object) -> bool:
    return value is None or sha_ok(value)


def _text(value: object) -> bool:
    return type(value) is bytes and len(value) <= MAX_TEXT_BYTES


@dataclass(frozen=True, repr=False)
class CommitInfo:
    sha: str
    parents: tuple[str, ...]
    tree: str
    committed_at: datetime
    message: bytes
    author_name: bytes
    committer_name: bytes

    def __post_init__(self) -> None:
        if (
            not sha_ok(self.sha)
            or type(self.parents) is not tuple
            or not all(sha_ok(parent) for parent in self.parents)
            or not sha_ok(self.tree)
            or type(self.committed_at) is not datetime
            or self.committed_at.tzinfo is not UTC
            or not all(
                _text(value) for value in (self.message, self.author_name, self.committer_name)
            )
        ):
            raise InvalidValue("a commit value has an invalid field")

    def __repr__(self) -> str:
        return f"<CommitInfo {self.sha}>"

    def __str__(self) -> str:
        return self.__repr__()


@dataclass(frozen=True, repr=False)
class TreeEntry:
    path: bytes
    mode: str
    kind: Kind
    sha: str
    size: int | None

    def __post_init__(self) -> None:
        blob = self.kind == "blob"
        if (
            type(self.path) is not bytes
            or not self.path
            or type(self.mode) is not str
            or type(self.kind) is not str
            or self.kind not in KINDS
            or not sha_ok(self.sha)
            or (blob and (type(self.size) is not int or self.size < 0))
            or (not blob and self.size is not None)
        ):
            raise InvalidValue("a tree entry has an invalid field")

    def __repr__(self) -> str:
        return f"<TreeEntry {self.kind} {self.sha}>"

    def __str__(self) -> str:
        return self.__repr__()


@dataclass(frozen=True, repr=False)
class TreeChange:
    status: Status
    old_path: bytes | None
    new_path: bytes | None
    old_sha: str | None
    new_sha: str | None

    def __post_init__(self) -> None:
        paths_ok = all(
            value is None or (type(value) is bytes and value)
            for value in (self.old_path, self.new_path)
        )
        if (
            type(self.status) is not str
            or self.status not in STATUSES
            or not paths_ok
            or not _sha_or_none(self.old_sha)
            or not _sha_or_none(self.new_sha)
            or (self.old_path is None and self.status != "added")
            or (self.new_path is None and self.status != "deleted")
        ):
            raise InvalidValue("a tree change has an invalid field")

    def __repr__(self) -> str:
        return f"<TreeChange {self.status}>"

    def __str__(self) -> str:
        return self.__repr__()
