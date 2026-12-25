"""Which sets of files are asked about for the snapshots of a search, and what the answer says of
each snapshot (``docs/work/M08-26.md`` decisions 2 and 3). Pure: no I/O.

The two snapshots of a repository mostly share nearly all files. Three sets are made of them then:
the files of both, and the rest of each. Every file of a snapshot is in exactly one of its sets, so
the snapshot may be read in full exactly when all of them may.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

Files = Sequence[UUID]


@dataclass(frozen=True, slots=True, repr=False)
class Sets[K: Hashable]:
    """The sets to ask about, none of them empty, and by snapshot the indexes of its own."""

    asked: Sequence[Files]
    parts: Mapping[K, Sequence[int]]

    def whole(self, seen: Collection[int]) -> list[K]:
        """The snapshots of which every set is among ``seen``, the indexes of the sets that may be
        seen in full. One without a set is none of them: nothing was asked about it."""
        return [
            key for key, parts in self.parts.items() if parts and all(one in seen for one in parts)
        ]


def _split(held: Sequence[Files], small: int) -> list[tuple[Files, tuple[int, ...]]]:
    """The sets of the snapshots of one repository, each with the places of those it is part of.
    A set may be empty."""
    if len(held) == 2:
        one, two = (frozenset(files) for files in held)
        shared = one & two
        if one == two:
            return [(held[0], (0, 1))]
        if len(shared) > small:
            return [
                (tuple(shared), (0, 1)),
                (tuple(one - shared), (0,)),
                (tuple(two - shared), (1,)),
            ]
    return [(files, (place,)) for place, files in enumerate(held)]


def sets_of[K: Hashable](
    snapshots: Mapping[K, Files], repository: Callable[[K], Hashable], small: int
) -> Sets[K]:
    """The sets for these complete snapshots, in which ``repository`` names the repository of each.

    Two snapshots of one repository with the same files make one set. When they share more than
    ``small`` files they make a set of those and one of the rest of each, if it has a rest. All
    others are one set each: a further set costs about as much as a few files more."""
    grouped: dict[Hashable, list[K]] = {}
    for key in snapshots:
        grouped.setdefault(repository(key), []).append(key)
    asked: list[Files] = []
    parts: dict[K, list[int]] = {key: [] for key in snapshots}
    for keys in grouped.values():
        for files, places in _split([snapshots[key] for key in keys], small):
            if files:
                for place in places:
                    parts[keys[place]].append(len(asked))
                asked.append(files)
    return Sets(asked, parts)
