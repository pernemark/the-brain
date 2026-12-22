"""``co_reference`` candidates: assets that name at least two of the same explicit targets (M09-9).

A target with more than ``MAX_TARGET_FANIN`` live subjects is ignored on both sides: it is in
neither the intersection nor the union of the Jaccard score. Reads ids, keys and anchors only and
takes no access decision.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

from brain.extraction.anchor_calc import parse_anchor
from brain.relationships import inference_calc as calc
from brain.relationships import inference_store as store
from brain.relationships.claims import Claim

MAX_TARGET_FANIN = 1000
CO_REFERENCE_MIN = 0.2
MIN_SHARED = 2


async def candidates(
    conn: store.AConn, subject: store.Subject, targets: Sequence[str]
) -> list[Claim]:
    """The claims for ``subject``, whose targets are ``targets``."""
    if len(targets) < MIN_SHARED:
        return []
    ids = calc.asset_ids_of(targets)
    hits = await store.subjects_of(conn, targets, ids, MAX_TARGET_FANIN)
    mine = set(hits)
    shared = Counter(x for found in hits.values() for x in found if x != subject.asset_id)
    # No asset sharing fewer than this can reach the minimum score: the union holds all of mine.
    needed = max(MIN_SHARED, math.ceil(CO_REFERENCE_MIN * len(mine) - 1e-9))
    near = [asset_id for asset_id, count in shared.items() if count >= needed]
    if not near:
        return []
    others = await store.targets_of(conn, near)
    extra = sorted(set().union(*others.values()) - set(targets))
    rare = set(await store.subjects_of(conn, extra, calc.asset_ids_of(extra), MAX_TARGET_FANIN))
    kept = mine | rare
    theirs = {asset_id: found & kept for asset_id, found in others.items()}
    ranked = calc.rank_co_reference(
        mine, theirs, minimum=CO_REFERENCE_MIN, shared=MIN_SHARED, limit=calc.MAX_CANDIDATES
    )
    claims: list[Claim] = []
    for asset_id, score in ranked:
        anchor = await store.first_anchor(conn, subject, sorted(mine & theirs[asset_id]))
        if anchor is None:  # the evidence went meanwhile: the digest makes the subject pending
            continue
        claims.append(
            Claim(
                subject.asset_id,
                "related_to",
                calc.asset_key(asset_id),
                asset_id,
                parse_anchor(anchor),
                "co_reference",
                None,
                score,
            )
        )
    return claims
