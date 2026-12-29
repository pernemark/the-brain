"""``not_hidden`` leaves out only what ``verify_hits`` refuses, and leaves out an asset for each
reason the rule knows (``docs/work/M10-21.md`` criterion 7). Synthetic data only."""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import replace
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.permissions.hidden_assets import not_hidden
from brain.permissions.hit_verification import Hit, verify_hits
from brain.permissions.scope_policy import EffectiveScope
from tests.permissions import set_support as s
from tests.permissions.set_support import ALICE, NOW, TEAM, WINDOWS, Item
from tests.permissions.support import AConn, user
from tests.permissions.test_set_visibility_property import SPOILS, Corpus, corpus, made_set

__all__ = ["corpus"]  # the fixture
pytestmark = pytest.mark.anyio
# PostgreSQL holds a time that no ``datetime`` holds: not decided, so left in for ``verify_hits``.
UNDECIDED = frozenset({"no such time"})


def packed(ids: Sequence[UUID]) -> bytes:
    return b"".join(one.bytes for one in ids)


async def left(conn: AConn, corpus: Corpus, ids: Sequence[UUID]) -> frozenset[UUID]:
    return await not_hidden(
        conn, ALICE, corpus.scope, packed(ids), freshness=WINDOWS, clock=lambda: NOW
    )


async def shown(corpus: Corpus, ids: Sequence[UUID]) -> set[UUID]:
    cursor = await corpus.conn.execute("SELECT id, current_revision_id FROM assets")
    current: dict[UUID, UUID | None] = dict(await cursor.fetchall())
    hits = [Hit(one, current.get(one) or uuid4(), None) for one in ids]
    found = await verify_hits(
        corpus.conn, ALICE, corpus.scope, hits, freshness=WINDOWS, clock=lambda: NOW
    )
    return {kept.asset.id for kept in found.hits}


@pytest.mark.parametrize("reason", SPOILS)
async def test_each_reason_is_left_out_beside_an_asset_that_stays(
    corpus: Corpus, reason: str
) -> None:
    good = Item(corpus.long)
    bad = SPOILS[reason](corpus, replace(good, id=uuid4()))
    await s.add(corpus.conn, [good, bad])
    ids = [good.id, bad.id, uuid4(), good.id]
    if reason in UNDECIDED:  # ``verify_hits`` itself refuses the whole batch with it
        assert await shown(corpus, [bad.id]) == set()
        assert await left(corpus.conn, corpus, ids) == {good.id, bad.id}
        return
    assert await shown(corpus, [good.id, bad.id]) == {good.id}
    assert await left(corpus.conn, corpus, ids) == {good.id}


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_what_it_leaves_out_is_refused(corpus: Corpus, seed: int) -> None:
    rng = random.Random(seed)
    spoils = [name for name in SPOILS if name not in UNDECIDED]
    items = [one for _ in range(60) for one in made_set(corpus, rng, rng.sample(spoils, 3))]
    await s.add(corpus.conn, items)
    ids = [one.id for one in items]
    visible = await shown(corpus, ids)
    kept = await left(corpus.conn, corpus, ids)
    assert visible <= kept
    assert len(visible) > 100
    assert len(set(ids) - kept) > 100


async def test_a_refused_pair_and_a_scope_without_sources_read_nothing(corpus: Corpus) -> None:
    class Never:
        async def execute(self, *args: Any, **kw: Any) -> Any:
            raise AssertionError("no statement")

    narrower = EffectiveScope(corpus.scope.sources, frozenset(), narrowed=False)
    empty = EffectiveScope(frozenset(), corpus.scope.principals, narrowed=False)
    other = user("bob", TEAM)
    for subject, scope in ((ALICE, narrower), (ALICE, empty), (other, corpus.scope)):
        assert (
            await not_hidden(cast(AConn, Never()), subject, scope, uuid4().bytes, freshness=WINDOWS)
            == frozenset()
        )


async def test_a_failure_of_the_read_is_raised(corpus: Corpus) -> None:
    class Failing:
        async def execute(self, query: Any, params: Any = None) -> Any:
            return await corpus.conn.execute(b"SELECT 1 / 0")

    with pytest.raises(psycopg.errors.DivisionByZero):
        await left(cast(AConn, Failing()), corpus, [uuid4()])
