"""``not_hidden`` leaves out only what ``verify_hits`` refuses, and leaves out an asset for each
reason the rule knows (``docs/work/M10-21.md`` criterion 7). Synthetic data only."""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.permissions.hidden_assets import _certainly_not, _Group, not_hidden
from brain.permissions.hit_verification import Hit, verify_hits
from brain.permissions.scope_policy import EffectiveScope
from tests.permissions import set_support as s
from tests.permissions.set_support import ALICE, NOW, OTHERS, TEAM, WINDOWS, Item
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
    if reason == "malformed principal":  # the list names the subject: left for ``verify_hits``
        assert await left(corpus.conn, corpus, ids) == {good.id, bad.id}
        return
    assert await left(corpus.conn, corpus, ids) == {good.id}


async def test_a_malformed_principal_beside_none_of_the_subjects_is_left_out(
    corpus: Corpus,
) -> None:
    good = Item(corpus.long)
    bad = replace(good, id=uuid4(), principals=(OTHERS, "no-kind"))
    await s.add(corpus.conn, [good, bad])
    assert await shown(corpus, [good.id, bad.id]) == {good.id}
    assert await left(corpus.conn, corpus, [good.id, bad.id]) == {good.id}


def seconds(age: float) -> Decimal:
    """The ``read_at`` that is ``age`` seconds old at ``NOW``, as PostgreSQL gives it."""
    return Decimal(str(NOW.timestamp())) - Decimal(str(age))


@pytest.mark.parametrize(
    ("earliest", "latest", "out"),
    [
        (7200, 5, False),  # stale and fresh
        (5, -60, False),  # fresh and to come
        (7200, -60, False),
        (7200, 7200, True),
        (-60, -60, True),
    ],
)
async def test_a_group_of_mixed_age_is_not_left_out(
    corpus: Corpus, earliest: int, latest: int, out: bool
) -> None:
    """The split by age in the statement only makes the groups smaller: the proofs hold without."""
    group = _Group(
        source_id=corpus.long,
        connector_type="fake",
        enabled=True,
        deleted=False,
        has_evidence=True,
        status="known",
        named=True,
        fetched=True,
        age=None,
        earliest=seconds(earliest),
        latest=seconds(latest),
        assets=b"",
    )
    assert _certainly_not(ALICE, corpus.scope, group, NOW, WINDOWS) is out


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


async def test_a_public_asset_stays_beside_a_hidden_one(corpus: Corpus) -> None:
    """``public`` is among what a list is compared with, though no subject holds it."""
    public = Item(corpus.long, principals=("public",))
    hidden = Item(corpus.long, principals=(OTHERS,))
    await s.add(corpus.conn, [public, hidden])
    assert await shown(corpus, [public.id, hidden.id]) == {public.id}
    assert await left(corpus.conn, corpus, [public.id, hidden.id]) == {public.id}


async def test_the_statement_is_never_prepared(corpus: Corpus) -> None:
    """With a prepared statement PostgreSQL may settle on a generic plan, in which each principal
    of each list is compared with each of the subject's in turn (``docs/work/M10-21.md``)."""
    good = Item(corpus.long)
    await s.add(corpus.conn, [good])
    corpus.conn.prepare_threshold = 0  # psycopg prepares whatever it may, at once
    for _ in range(8):
        assert await left(corpus.conn, corpus, [good.id]) == {good.id}
        await corpus.conn.execute("SELECT 'a statement that is prepared'")
    cursor = await corpus.conn.execute("SELECT statement FROM pg_prepared_statements")
    prepared = [str(row[0]) for row in await cursor.fetchall()]
    assert any("a statement that is prepared" in one for one in prepared)
    assert not any("octet_length" in one for one in prepared)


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
        async def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
            return await corpus.conn.execute(b"SELECT 1 / 0")

    with pytest.raises(psycopg.errors.DivisionByZero):
        await left(cast(AConn, Failing()), corpus, [uuid4()])
