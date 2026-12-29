"""Parser of a Confluence Data Center space permission listing (M06-19). Pure: no I/O.

The reference from 9.1 on gives an array of entries, not paged, for a whole space, for anonymous
visitors and for one group. An entry is an ``operation`` (``targetType``, ``operationKey``), a
``subject`` (``displayName``, ``type``) and a ``spaceKey``. Anything else raises
:class:`PermissionUnknown` (fixed text). Only ``read`` on ``space``, for the space asked, is a
view.

A subject has a shown name and a type, and no key. The whole listing therefore only says which
groups **may** be meant: each is then asked for by its name, and that answer decides. Nobody else
is looked for by a shown name.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.confluence.access_model import unknown
from brain.connectors.confluence.principal_policy import fold_group_name

GROUP = "group"
MAX_SPACE_GROUPS = 200


@dataclass(frozen=True, repr=False)
class Entry:
    """One permission: whether it views the space asked, the subject's type and shown name."""

    views: bool
    kind: str
    name: str | None

    def __repr__(self) -> str:
        return "<Entry>"


@dataclass(frozen=True, repr=False)
class Candidates:
    """The groups to ask for, by the name the source shows (one for each folded name, in the
    order of the folded names), whether that is all of them, and the viewers left out."""

    names: tuple[str, ...]
    complete: bool
    others: int

    def __repr__(self) -> str:
        return f"<Candidates {len(self.names)} groups>"


def _refuse() -> Exception:
    return unknown("a Confluence space permission listing is not in the documented shape")


def _entry(value: object, space_key: str) -> Entry:
    if type(value) is not dict:
        raise _refuse()
    operation, subject, key = value.get("operation"), value.get("subject"), value.get("spaceKey")
    if type(operation) is not dict or type(subject) is not dict or type(key) is not str:
        raise _refuse()
    target, action = operation.get("targetType"), operation.get("operationKey")
    kind, name = subject.get("type"), subject.get("displayName")
    if type(target) is not str or type(action) is not str or type(kind) is not str:
        raise _refuse()
    if kind == GROUP and type(name) is not str:
        raise _refuse()
    views = target == "space" and action == "read" and key == space_key
    return Entry(views, kind, name if type(name) is str else None)


def parse_entries(body: object, space_key: str) -> tuple[Entry, ...]:
    """Every entry of one listing."""
    if type(body) is not list:
        raise _refuse()
    return tuple(_entry(value, space_key) for value in body)


def views(entries: tuple[Entry, ...]) -> bool:
    return any(entry.views for entry in entries)


def views_as_group(entries: tuple[Entry, ...], asked: str) -> bool:
    """Whether the answer for the group ``asked`` views the space: only an entry that names a
    group of the same folded name counts."""
    wanted = fold_group_name(asked)
    return any(
        e.views and e.kind == GROUP and e.name is not None and fold_group_name(e.name) == wanted
        for e in entries
    )


def candidates(entries: tuple[Entry, ...]) -> Candidates:
    """The groups of the whole listing that may view the space."""
    shown = sorted({e.name for e in entries if e.views and e.kind == GROUP and e.name is not None})
    by_folded: dict[str, str] = {}
    for name in shown:
        by_folded.setdefault(fold_group_name(name), name)
    kept = tuple(name for _, name in sorted(by_folded.items())[:MAX_SPACE_GROUPS])
    others = len({(e.kind, e.name) for e in entries if e.views and e.kind != GROUP})
    return Candidates(kept, len(by_folded) <= MAX_SPACE_GROUPS, others)
