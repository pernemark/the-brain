"""Which files Zoekt is asked about in one search (``docs/work/M08-5.md``, second amendment of
2026-12-23). Pure: no I/O and no access decision.

Zoekt's candidates share a budget, so a file the caller may not see must not become one: a caller
who can fill the budget would read from what falls out of it whether a hidden file holds a text.
The input says of every file of a served snapshot whether it was just verified for this caller
(*shown*). The selection names no other file, and depends on the others only by their number.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final
from uuid import UUID

# Paths in one search request, over all repositories.
MAX_INCLUDED_PATHS: Final = 2000
MAX_EXCLUDED_PATHS: Final = 200

type Ids = tuple[UUID, UUID]


@dataclass(frozen=True, slots=True, repr=False)
class Repository:
    """The snapshot Zoekt serves of one repository. ``shown`` maps the path of each shown file to
    its asset and revision; ``hidden`` is the paths of all others. ``complete`` says that together
    they are every file of the archive."""

    name: str
    snapshot: str
    shown: Mapping[str, Ids]
    hidden: Sequence[str]
    complete: bool

    def __repr__(self) -> str:
        return "<Repository>"


@dataclass(frozen=True, slots=True, repr=False)
class Selection:
    """What to ask for: ``whole`` repositories by name, and repositories with the only paths to
    search (``included``) or with the paths to leave out (``excluded``)."""

    whole: tuple[str, ...]
    included: tuple[tuple[str, tuple[str, ...]], ...]
    excluded: tuple[tuple[str, tuple[str, ...]], ...]

    def __repr__(self) -> str:
        return "<Selection>"

    @property
    def names(self) -> frozenset[str]:
        """The repositories asked."""
        partial = (name for name, _ in (*self.included, *self.excluded))
        return frozenset((*self.whole, *partial))


def _fitting(
    offered: Iterable[tuple[str, Iterable[str]]], limit: int
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The offers that fit in ``limit`` paths together, those with the fewest paths first, then by
    name."""
    taken: list[tuple[str, tuple[str, ...]]] = []
    paths_of = [(name, tuple(sorted(paths))) for name, paths in offered]
    for name, paths in sorted(paths_of, key=lambda offer: (len(offer[1]), offer[0])):
        limit -= len(paths)
        if limit < 0:
            break  # no later one has fewer paths
        taken.append((name, paths))
    return tuple(taken)


def select(repositories: Iterable[Repository]) -> Selection:
    """The selection for the served repositories, each named once. One without a shown file, and
    one that fits neither limit, is not asked."""
    seen = [repository for repository in repositories if repository.shown]
    whole = sorted(found.name for found in seen if found.complete and not found.hidden)
    partial = [found for found in seen if found.hidden or not found.complete]
    included = _fitting(((found.name, found.shown) for found in partial), MAX_INCLUDED_PATHS)
    taken = {name for name, _ in included}
    rest = [found for found in partial if found.complete and found.name not in taken]
    excluded = _fitting(((found.name, found.hidden) for found in rest), MAX_EXCLUDED_PATHS)
    return Selection(tuple(whole), included, excluded)
