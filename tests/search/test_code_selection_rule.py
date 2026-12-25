"""The snapshots that code search selects are those that a plain question finds readable (M08-26
criterion 1): each complete one whose files, all in one set, are whole. Repositories made up from
fixed seeds, with the two snapshots of each in every relation; real PostgreSQL; synthetic data
only."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from brain.permissions.set_visibility import whole_sets
from brain.search import code_items_policy, code_search
from brain.search import code_manifest as manifest
from brain.search.code_manifest import SnapshotKey
from tests.permissions.set_support import Item, add
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld
from tests.search.selection_support import NEW, OLD, item, keep
from tests.search.support import BOB

pytestmark = pytest.mark.anyio

SMALL = 4
REPOSITORIES = 150
SIZES = (1, SMALL - 1, SMALL, SMALL + 1, 3 * SMALL)
BAD_PATHS = ("%2E%2E/a.txt", "%zz", "%FF")

# A repository: the files (by number) of both snapshots, of the older alone, of the newer alone.
Parts = tuple[int, int, int]


def one(rng: random.Random) -> Parts:
    return 0, 0, rng.choice(SIZES)


def equal(rng: random.Random) -> Parts:
    return rng.choice(SIZES), 0, 0


def disjoint(rng: random.Random) -> Parts:
    return 0, rng.choice(SIZES), rng.choice(SIZES)


def inside(rng: random.Random) -> Parts:
    """One inside the other."""
    rests = [0, rng.choice(SIZES)]
    rng.shuffle(rests)
    return rng.choice(SIZES), rests[0], rests[1]


def overlapping(rng: random.Random) -> Parts:
    return rng.choice(SIZES), rng.choice(SIZES), rng.choice(SIZES)


SHAPES = (one, equal, disjoint, inside, overlapping, overlapping, overlapping)
PLACES = ("first", "last", "common", "older rest", "newer rest")
DAMAGE = ("a lost row", "no rows", "a path without a name")


def bad_items(source: UUID) -> list[Item]:
    """A file in each state that hides it."""
    good = item(source)
    return [
        item(source, BOB),
        replace(good, deleted=True),
        replace(good, status=None),
        replace(good, status="unknown", principals=()),
        replace(good, revision="failed"),
        replace(good, read_at=datetime.now(UTC) - timedelta(days=2)),
    ]


@dataclass
class Corpus:
    """What is written, and what each snapshot was made to be."""

    source: UUID
    rng: random.Random
    items: list[Item] = field(default_factory=list)
    kept: dict[tuple[int, str], dict[str, UUID]] = field(default_factory=dict)
    lost: list[tuple[int, str, str]] = field(default_factory=list)
    unnamed: list[tuple[int, str, str, str]] = field(default_factory=list)
    bad: dict[tuple[int, str], int] = field(default_factory=dict)
    broken: set[tuple[int, str]] = field(default_factory=set)
    seen: Counter[str] = field(default_factory=Counter)

    def repository(self, repo: int) -> None:
        rng = self.rng
        shape = rng.choice(SHAPES)
        both, old, new = shape(rng)
        # The names are in an order of their own, so the first file by path is in any part.
        names = [f"{number:03d}.txt" for number in rng.sample(range(1000), both + old + new)]
        shared = names[:both]
        snapshots = {NEW: shared + names[both + old :]}
        if shape is not one:
            snapshots[OLD] = shared + names[both : both + old]
        self.seen[shape.__name__] += 1
        if both and old and new:
            self.seen[f"{both} shared"] += 1
        hidden = self.hide(snapshots, shared)
        files = {name: self.file(name in hidden) for name in names}
        for snapshot, held in snapshots.items():
            key = repo, snapshot
            self.kept[key] = {name: files[name] for name in held}
            self.bad[key] = len(hidden & set(held))
        if rng.random() < 0.15:
            self.damage(repo, snapshots)

    def hide(self, snapshots: dict[str, list[str]], shared: list[str]) -> set[str]:
        """Nothing, one file at a named place, or some."""
        rng = self.rng
        drawn = rng.random()
        if drawn < 0.35:
            return set()
        held = snapshots[rng.choice(sorted(snapshots))]
        places = {
            "first": [min(held)],
            "last": [max(held)],
            "common": shared,
            "older rest": [name for name in snapshots.get(OLD, []) if name not in shared],
            "newer rest": [name for name in snapshots[NEW] if name not in shared],
        }
        place = rng.choice([name for name in PLACES if places[name]])
        self.seen[place] += 1
        count = 1 if drawn < 0.85 else rng.randint(1, len(places[place]))
        return set(rng.sample(places[place], count))

    def file(self, hidden: bool) -> UUID:
        made = self.rng.choice(bad_items(self.source)) if hidden else item(self.source)
        self.items.append(made)
        return made.id

    def damage(self, repo: int, snapshots: dict[str, list[str]]) -> None:
        """One snapshot or both, which then are not complete."""
        rng = self.rng
        kind = rng.choice(DAMAGE)
        self.seen[kind] += 1
        for snapshot in rng.sample(sorted(snapshots), rng.randint(1, len(snapshots))):
            self.broken.add((repo, snapshot))
            held = snapshots[snapshot]
            if kind == "a path without a name":
                self.unnamed.append((repo, snapshot, rng.choice(held), rng.choice(BAD_PATHS)))
            else:
                gone = held if kind == "no rows" else [rng.choice(held)]
                self.lost += [(repo, snapshot, name) for name in gone]

    async def write(self, conn: Any) -> None:
        await add(conn, self.items)
        await keep(conn, self.source, self.kept)
        where = b"WHERE source_id = %s AND repo_key = %s AND snapshot = %s AND path = %s"
        for repo, snapshot, name in self.lost:
            values = (self.source, f"r{repo}", snapshot, name)
            await conn.execute(b"DELETE FROM code_index_files " + where, values)
        for repo, snapshot, name, path in self.unnamed:
            changed = (path, self.source, f"r{repo}", snapshot, name)
            await conn.execute(b"UPDATE code_index_files SET path = %s " + where, changed)

    def made_whole(self) -> set[SnapshotKey]:
        return {
            SnapshotKey(self.source, f"r{repo}", snapshot)
            for (repo, snapshot), bad in self.bad.items()
            if bad == 0 and (repo, snapshot) not in self.broken
        }


async def plain(conn: Any, caller: Any, sources: list[UUID]) -> set[SnapshotKey]:
    """The rule without any step saved: every snapshot, all its rows, one set."""
    cursor = await conn.execute(
        b"SELECT s.source_id, s.repo_key, s.snapshot, s.files, f.path, f.asset_id "
        b"FROM code_index_snapshots s JOIN code_index_files f USING (source_id, repo_key, snapshot)"
        b" WHERE s.source_id = ANY(%s)",
        (sources,),
    )
    files: dict[SnapshotKey, int] = {}
    held: dict[SnapshotKey, dict[str, UUID]] = {}
    for source, repo, snapshot, count, path, asset in await cursor.fetchall():
        key = SnapshotKey(source, repo, snapshot)
        files[key] = count
        held.setdefault(key, {})[path] = asset
    complete = [
        key
        for key, assets in held.items()
        if len(assets) == files[key]
        and all(code_items_policy.name_of(path) is not None for path in assets)
    ]
    sets = [list(held[key].values()) for key in complete]
    whole = await whole_sets(conn, caller.subject, caller.scope, sets, freshness=caller.freshness)
    return {key for index, key in enumerate(complete) if index in whole}


@pytest.fixture
def lowered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(code_search, "SMALL", SMALL)
    monkeypatch.setattr(manifest, "MAX_SNAPSHOTS", 7)


@pytest.mark.usefixtures("lowered")
@pytest.mark.parametrize("seed", range(4))
async def test_the_selection_is_that_of_the_plain_question(code: CodeWorld, seed: int) -> None:
    rng = random.Random(seed)
    # The same repository keys in three sources, the last not asked about.
    corpora = [Corpus(await code.source(), rng) for _ in range(3)]
    async with code.connect() as conn:
        for corpus in corpora:
            for repo in range(1, REPOSITORIES // 3 + 1):
                corpus.repository(repo)
            await corpus.write(conn)
    asked = [corpus.source for corpus in corpora[:2]]
    async with code.connect() as conn:
        caller = code_search._Caller(
            conn, q.alice(), q.scope(q.alice(), *asked), q.DAY, None, lambda: datetime.now(UTC)
        )
        found = await code_search._readable(caller, frozenset(map(str, asked)))
        expected = await plain(conn, caller, asked)
    keys = [key for _, key in found]
    assert len(keys) == len(set(keys))
    assert set(keys) == expected == corpora[0].made_whole() | corpora[1].made_whole()
    assert {name for name, _ in found} == {
        c.repository_name(key.source_id, int(key.repo_key[1:])) for key in expected
    }
    assert all(
        name == c.repository_name(key.source_id, int(key.repo_key[1:])) for name, key in found
    )

    # What the corpus holds.
    snapshots = [bad for corpus in corpora[:2] for bad in corpus.bad.values()]
    assert len(expected) >= len(snapshots) / 5
    assert snapshots.count(1) >= len(snapshots) / 5
    seen = sum((corpus.seen for corpus in corpora[:2]), Counter[str]())
    shapes = {shape.__name__ for shape in SHAPES} | {f"{size} shared" for size in SIZES}
    assert set(seen) == shapes | {*PLACES, *DAMAGE}
