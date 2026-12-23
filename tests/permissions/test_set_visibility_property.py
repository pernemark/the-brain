"""``whole_sets`` says exactly what ``verify_hits`` says of every asset of a set (M08-16 criterion
1). A generated corpus with fixed seeds on real PostgreSQL; synthetic data only."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from typing import get_args
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.permissions import evaluator, set_visibility
from brain.permissions.hit_verification import Hit, verify_hits
from brain.permissions.permission_policy import Reason
from brain.permissions.scope_policy import EffectiveScope
from brain.permissions.set_visibility import whole_sets
from brain.testing.postgres import MIGRATIONS
from tests.permissions import set_support as s
from tests.permissions.set_support import ALICE, NOW, OTHERS, TEAM, WINDOWS, Item
from tests.permissions.support import AConn, new_source

pytestmark = pytest.mark.anyio

SETS = 300


@dataclass
class Corpus:
    conn: AConn
    long: UUID  # a window of one hour
    long_too: UUID
    brief: UUID  # a window of one minute
    disabled: UUID
    outside: UUID  # enabled, and not in the scope
    live: UUID  # a collection of ``long``
    retired: UUID

    @property
    def scope(self) -> EffectiveScope:
        return s.scope(self.long, self.long_too, self.brief, self.disabled, principals=ALICE)


async def collection(conn: AConn, source: UUID, *, retired: bool) -> UUID:
    made = uuid4()
    await conn.execute(
        "INSERT INTO collections (id, source_id, external_id, name, retired_at) "
        "VALUES (%s, %s, 'c-' || %s, 'c', CASE WHEN %s THEN now() END)",
        (made, source, made.hex, retired),
    )
    return made


@pytest.fixture
async def corpus(empty_database_url: str) -> AsyncIterator[Corpus]:
    """A database of the test's own, without the constraint that forbids a missing collection."""
    upgrade(MIGRATIONS, empty_database_url)
    async with await psycopg.AsyncConnection.connect(empty_database_url, autocommit=True) as conn:
        await conn.execute(b"ALTER TABLE assets DROP CONSTRAINT assets_collection_fk")
        long = await new_source(conn)
        yield Corpus(
            conn,
            long,
            await new_source(conn),
            await new_source(conn, connector_type="brief"),
            await new_source(conn, enabled=False),
            await new_source(conn),
            await collection(conn, long, retired=False),
            await collection(conn, long, retired=True),
        )


# Each makes a visible asset invisible by one fact.
Spoil = Callable[[Corpus, Item], Item]
SPOILS: dict[str, Spoil] = {
    "deleted": lambda _, one: replace(one, deleted=True),
    "retired collection": lambda c, one: replace(one, source=c.long, collection=c.retired),
    "missing collection": lambda _, one: replace(one, collection=uuid4()),
    "another source's collection": lambda c, one: replace(
        one, source=c.long_too, collection=c.live
    ),
    "no evidence": lambda _, one: replace(one, status=None),
    "unknown": lambda _, one: replace(one, status="unknown", principals=()),
    "error": lambda _, one: replace(one, status="error", principals=()),
    "known, to nobody": lambda _, one: replace(one, principals=()),
    "malformed principal": lambda _, one: replace(one, principals=(*one.principals, "no-kind")),
    "future": lambda _, one: replace(one, read_at=NOW + s.MICROSECOND),
    "stale": lambda _, one: replace(one, read_at=NOW - s.HOUR),
    "stale for its type": lambda c, one: replace(one, source=c.brief, read_at=NOW - s.MINUTE),
    "no such time": lambda _, one: replace(one, read_at="infinity"),
    "disabled source": lambda c, one: replace(one, source=c.disabled),
    "source out of scope": lambda c, one: replace(one, source=c.outside),
    "no grant": lambda _, one: replace(one, principals=(OTHERS,)),
    "no revision": lambda _, one: replace(one, revision=None),
    "failed": lambda _, one: replace(one, revision="failed"),
    "denied": lambda _, one: replace(one, revision="denied"),
    "skipped": lambda _, one: replace(one, revision="skipped"),
}
GRANTS = (
    (TEAM,),
    (TEAM, OTHERS),
    (OTHERS, TEAM),
    (TEAM, TEAM),
    ("public",),
    (OTHERS, "public"),
)


def good(corpus: Corpus, random_: random.Random) -> Item:
    source, seconds = random_.choice(
        ((corpus.long, 3600), (corpus.long_too, 3600), (corpus.brief, 60))
    )
    age = s.MICROSECOND * random_.randrange(seconds * 1_000_000)
    held = corpus.live if source == corpus.long and random_.random() < 0.5 else None
    return Item(source, random_.choice(GRANTS), read_at=NOW - age, collection=held)


def made_set(corpus: Corpus, random_: random.Random, spoils: list[str]) -> list[Item]:
    """A few kinds of good assets, several of each, with one asset for each of ``spoils``."""
    kinds = [good(corpus, random_) for _ in range(random_.randint(1, 3))]
    items = [
        replace(kind, id=uuid4(), read_at=NOW - s.MICROSECOND * random_.randrange(60_000_000))
        for kind in kinds
        for _ in range(random_.randint(1, 4))
    ]
    items += [SPOILS[name](corpus, replace(random_.choice(items), id=uuid4())) for name in spoils]
    random_.shuffle(items)
    return items


@pytest.mark.parametrize(("seed", "piece"), [(1, set_visibility.MAX_IDS), (2, 7), (3, 1)])
async def test_a_set_is_whole_exactly_when_every_hit_is_kept(
    corpus: Corpus, seed: int, piece: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(set_visibility, "MAX_IDS", piece)
    random_ = random.Random(seed)
    names = list(SPOILS) * SETS  # each in turn, so that none is left out
    sets: list[list[Item]] = []
    for _ in range(SETS):
        count = random_.choice((0, 0, 1, 1, 1, random_.randint(2, 4)))
        sets.append(made_set(corpus, random_, [names.pop(0) for _ in range(count)]))
    items = [one for made in sets for one in made]
    await s.add(corpus.conn, items)

    given = [[one.id for one in made] for made in sets]
    for ids in random_.sample(given, 30):  # an id twice in a set, and in two sets
        ids.append(random_.choice(ids))
        ids.append(random_.choice(random_.choice(given)))
    cursor = await corpus.conn.execute("SELECT id, current_revision_id FROM assets")
    current = dict(await cursor.fetchall())

    expected, one_bad = set(), 0
    for index, ids in enumerate(given):
        hits = [Hit(one, current[one], None) for one in ids]
        verified = await verify_hits(
            corpus.conn, ALICE, corpus.scope, hits, freshness=WINDOWS, clock=lambda: NOW
        )
        if len(verified.hits) == len(ids):
            expected.add(index)
        single = [
            await verify_hits(
                corpus.conn, ALICE, corpus.scope, [hit], freshness=WINDOWS, clock=lambda: NOW
            )
            for hit in dict.fromkeys(hits)
        ]
        one_bad += sum(not found.hits for found in single) == 1
    assert len(expected) >= SETS / 5
    assert one_bad >= SETS / 5
    found = await whole_sets(
        corpus.conn, ALICE, corpus.scope, given, freshness=WINDOWS, clock=lambda: NOW
    )
    assert found == expected

    if seed == 1:  # the corpus holds every reason of the rule
        reasons = Counter(
            [
                (
                    await evaluator.decide(
                        corpus.conn,
                        ALICE,
                        corpus.scope,
                        one.id,
                        freshness=WINDOWS,
                        clock=lambda: NOW,
                    )
                ).reason
                for one in items
            ]
        )
        assert set(reasons) == set(get_args(Reason))
