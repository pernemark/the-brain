"""Pure rules of relationship inference (M09-9): keys, vectors, scores and top-k. No I/O."""

from __future__ import annotations

import heapq
import math
import struct
from collections.abc import Mapping, Sequence, Set
from uuid import UUID

from brain.core.exact_types import is_exactly
from brain.relationships.errors import InvalidClaim

MAX_CANDIDATES = 20
_PREFIX = "asset:"


def asset_key(asset_id: UUID) -> str:
    """``asset:`` and the canonical text of the id; anything but exactly a ``UUID`` is refused."""
    if not is_exactly(asset_id, UUID):
        raise InvalidClaim("an asset key needs a UUID")
    return _PREFIX + str(asset_id)


def asset_ids_of(targets: Sequence[str]) -> list[UUID]:
    """The ids of the targets that are canonical ``asset:`` keys."""
    found: list[UUID] = []
    for target in targets:
        if target.startswith(_PREFIX):
            try:
                value = UUID(target[len(_PREFIX) :])
            except ValueError:
                continue
            if asset_key(value) == target:
                found.append(value)
    return found


def pack(vector: Sequence[float]) -> bytes:
    """Little-endian float32."""
    return struct.pack(f"<{len(vector)}f", *vector)


def unpack(data: bytes) -> tuple[float, ...]:
    return struct.unpack(f"<{len(data) // 4}f", data)


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """The dot product of two unit vectors, clamped to [0, 1]."""
    return min(1.0, max(0.0, float(math.sumprod(left, right))))


def jaccard(left: Set[str], right: Set[str]) -> float:
    union = len(left | right)
    return len(left & right) / union if union else 0.0


class TopK:
    """The ``k`` best (score, id) pairs: highest score first, then the lowest id."""

    def __init__(self, k: int) -> None:
        self._k = k
        self._heap: list[tuple[float, int, UUID]] = []

    def add(self, score: float, asset_id: UUID) -> None:
        item = (score, -asset_id.int, asset_id)
        if len(self._heap) < self._k:
            heapq.heappush(self._heap, item)
        elif item > self._heap[0]:
            heapq.heapreplace(self._heap, item)

    def ranked(self) -> list[tuple[UUID, float]]:
        return [(asset_id, score) for score, _, asset_id in sorted(self._heap, reverse=True)]


def rank_co_reference(
    mine: Set[str], others: Mapping[UUID, Set[str]], *, minimum: float, shared: int, limit: int
) -> list[tuple[UUID, float]]:
    """The assets of ``others`` that share at least ``shared`` targets with ``mine`` and score at
    least ``minimum``, best first."""
    top = TopK(limit)
    for asset_id, theirs in others.items():
        score = jaccard(mine, theirs)
        if len(mine & theirs) >= shared and score >= minimum:
            top.add(score, asset_id)
    return top.ranked()
