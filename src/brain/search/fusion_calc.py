"""Reciprocal rank fusion of verified candidate lists (``docs/work/M08-4.md`` 5). Pure: no I/O.

The lists hold verified hits only, in rank order, so every rank and position here counts what the
caller may see and nothing else: fusing first and dropping the rest after would let an invisible
document move a visible one.
"""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from typing import Final
from uuid import UUID

RRF_K: Final = 60

Chunk = tuple[UUID, int]


def fused_assets(lists: Sequence[Sequence[Chunk]]) -> list[UUID]:
    """The assets by the sum of ``1 / (RRF_K + rank)`` over the lists they are in, highest first;
    then by their best rank, then by id. An asset ranks where its first chunk does."""
    scores: dict[UUID, Fraction] = {}
    best: dict[UUID, int] = {}
    for found in lists:
        for rank, asset in enumerate(dict.fromkeys(asset for asset, _ in found), start=1):
            scores[asset] = scores.get(asset, Fraction()) + Fraction(1, RRF_K + rank)
            best[asset] = min(best.get(asset, rank), rank)
    return sorted(scores, key=lambda asset: (-scores[asset], best[asset], str(asset)))


def passage_chunks(lists: Sequence[Sequence[Chunk]], limit: int) -> dict[UUID, list[int]]:
    """At most ``limit`` distinct chunks of each asset, by their best position in either list and
    then by number."""
    best: dict[Chunk, int] = {}
    for found in lists:
        for position, chunk in enumerate(found):
            best[chunk] = min(best.get(chunk, position), position)
    chosen: dict[UUID, list[int]] = {}
    for asset, number in sorted(best, key=lambda chunk: (best[chunk], chunk[1])):
        numbers = chosen.setdefault(asset, [])
        if len(numbers) < limit:
            numbers.append(number)
    return chosen
