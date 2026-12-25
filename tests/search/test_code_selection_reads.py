"""What a code search reads to select its repositories (M08-26 criteria 3 to 5): one file of a
hidden repository, the same statements whatever the sources hold, and nothing hidden when the
catalog changes between them. A scripted Zoekt; real PostgreSQL; synthetic data only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from copy import copy
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest

from brain.search import code_manifest as manifest
from brain.search import code_search
from brain.search.code_results import CodeResults
from tests.permissions.set_support import add
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld
from tests.search.selection_support import (
    FIRST_FILES,
    NEW,
    OLD,
    SELECTION,
    item,
    keep,
    paths,
    repository,
    watch,
)
from tests.search.support import ALICE, BOB
from tests.search.test_code_index_groups import named

pytestmark = pytest.mark.anyio

FILES = 50
EMPTY = CodeResults((), False, None)


def serving(source: UUID, *repositories: int) -> q.Tapped:
    """A Zoekt that serves these at their newest snapshots and finds nothing in them."""
    return c.scripted(listed={c.repository_name(source, repo): NEW for repo in repositories})


def asked(tapped: q.Tapped) -> list[str]:
    """The repositories that Zoekt's list was asked about."""
    return [name for done in tapped.of("/api/list") for name in named(done.request["Q"])]


def ids(value: object) -> set[UUID]:
    """Every id in the parameters of a statement."""
    if isinstance(value, UUID):
        return {value}
    if isinstance(value, (list, tuple)):
        return {one for part in value for one in ids(part)}
    return set()


# --- criterion 3: a hidden repository is read by one file ----------------------------------------


async def test_a_hidden_repository_is_read_by_one_file(code: CodeWorld) -> None:
    """Alone in its source, and beside a readable one. Nothing of a source that is not asked about
    is read."""
    alone, both = await code.source(), await code.source()
    mine = await repository(code, both, 3, FILES)
    for source, readable in ((alone, set[str]()), (both, {"r3"})):
        hidden = await repository(code, source, 1, FILES, range(FILES + 1))
        watched = watch(code)
        tapped = serving(source, 1, 3)
        await code.find("needle", source, transport=tapped)
        ids_sent = {asset for one in watched.sent for asset in ids(one.params)} - {source}
        assert ids_sent == {hidden.first} | (set(mine.assets.values()) if readable else set())
        read = {repo for one in watched.sent for _, repo in one.repositories}
        assert read == readable
        assert asked(tapped) == [c.repository_name(source, 3)] * len(readable)


async def test_a_repository_hidden_in_its_last_file_is_read_whole(code: CodeWorld) -> None:
    """Its first file is visible, so every file is asked about, the first one too."""
    source = await code.source()
    # The last one that both snapshots hold.
    part = await repository(code, source, 1, FILES, {FILES - 2})
    watched = watch(code)
    tapped = serving(source, 1)
    assert await code.find("needle", source, transport=tapped) == EMPTY
    first, _, last = (one for one in watched.sent if one.kind != FIRST_FILES)
    assert first.assets == [part.first]
    assert set(last.assets) == set(part.assets.values())
    assert tapped.exchanges == []


@pytest.mark.parametrize("more", [0, 1])
async def test_the_first_file_of_a_small_repository_is_not_asked_about(
    code: CodeWorld, more: int
) -> None:
    source = await code.source()
    made = await repository(code, source, 1, code_search.SMALL + more, {0})
    watched = watch(code)
    tapped = serving(source, 1)
    assert await code.find("needle", source, transport=tapped) == EMPTY
    _, first, manifests, last = watched.sent
    assert first.assets == [made.first] * more
    assert manifests.repositories == (set() if more else {(source, "r1")})
    assert set(last.assets) == (set() if more else set(made.assets.values()))
    assert tapped.exchanges == []


async def test_a_snapshot_without_any_row_is_left_out_at_once(code: CodeWorld) -> None:
    """Of two readable snapshots of which the older lost every row, the newer alone is read."""
    source = await code.source()
    made = await repository(code, source, 1, FILES)
    await code.execute("DELETE FROM code_index_files WHERE snapshot = %s", OLD)
    watched = watch(code)
    tapped = serving(source, 1)
    await code.find("needle", source, transport=tapped)
    _, first, manifests, last = (one for one in watched.sent if one.kind is not None)
    assert first.assets == [made.first]
    assert manifests.params == ([source], ["r1"], [NEW])
    assert len(last.assets) == FILES
    assert asked(tapped) == [c.repository_name(source, 1)]


async def test_what_both_snapshots_hold_is_asked_about_once(code: CodeWorld) -> None:
    source = await code.source()
    made = await repository(code, source, 1, FILES)
    watched = watch(code)
    tapped = serving(source, 1)
    await code.find("needle", source, transport=tapped)
    assert sorted(watched.selection[-1].assets) == sorted(made.assets.values())
    assert asked(tapped) == [c.repository_name(source, 1)]


def nodes(plan: Any, below: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every node of a plan with the types of those above it."""
    yield below, plan
    for one in plan.get("Plans", []):
        yield from nodes(one, (*below, plan["Node Type"]))


async def test_the_first_file_is_one_row_of_the_index(code: CodeWorld) -> None:
    """The plan over 80 snapshots of 200 files and 20 of 4, with the tables analysed: one row of
    the primary key for each large snapshot, none for a small one, and nothing sorts or groups
    files."""
    source = await code.source()
    items = [item(source) for _ in range(200)]
    held = {path: one.id for path, one in zip(paths(200), items, strict=True)}
    few = {path: held[path] for path in paths(4)}
    kept = {(repo, snapshot): held for repo in range(1, 41) for snapshot in (OLD, NEW)}
    kept |= {(repo, snapshot): few for repo in range(41, 51) for snapshot in (OLD, NEW)}
    async with code.connect() as conn:
        await add(conn, items)
        await keep(conn, source, kept)
    await code.execute("ANALYZE")
    # The statement as it is sent, with its parameters.
    watched = watch(code)
    async with code.connect() as conn:
        found = await manifest.first_files(conn, {str(source)}, code_search.SMALL)
        assert len(found) == 100
        assert set(found.values()) == {held[min(held)], None}
        (sent,) = watched.sent
        explain = b"EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + sent.query
        cursor = await conn.execute(explain, sent.params, prepare=False)
        (((plan,),),) = await cursor.fetchall()
    files = [
        (above, node)
        for above, node in nodes(plan["Plan"])
        if node.get("Relation Name") == "code_index_files"
    ]
    ((above, scan),) = files
    assert scan["Node Type"] in ("Index Scan", "Index Only Scan")
    assert scan["Index Name"] == "code_index_files_pkey"
    assert (scan["Actual Loops"], scan["Actual Rows"]) == (80, 1)
    assert scan.get("Rows Removed by Filter", 0) == 0
    # Directly under the limit, but for the check of the number of files: nothing sorts or groups.
    assert [one for one in above if one != "Result"][-1] == "Limit"


# --- criterion 4: a change between the reads -----------------------------------------------------

GRANT = (
    "WITH e AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
    "SELECT unnest(%s::uuid[]), 'known', ARRAY[%s], now() RETURNING id, asset_id) "
    "UPDATE assets SET current_evidence_id = e.id FROM e WHERE assets.id = e.asset_id"
)


@dataclass
class Changing:
    """A repository of which both snapshots are readable, and a file that is hidden."""

    code: CodeWorld
    assets: list[UUID]
    hidden: UUID

    async def grant(self, *assets: UUID, to: str = BOB) -> None:
        await self.code.execute(GRANT, list(assets), to)

    async def delete(self, asset: UUID) -> None:
        await self.code.execute("UPDATE assets SET deleted_at = now() WHERE id = %s", asset)

    async def rewrite(self, *, add: bool) -> None:
        """The hidden file is in both manifests, in place of another or as one more."""
        if add:
            await self.code.execute(
                "INSERT INTO code_index_files (source_id, repo_key, snapshot, path, asset_id, "
                "revision_id) SELECT source_id, repo_key, snapshot, 'z.txt', r.asset_id, r.id "
                "FROM code_index_snapshots, asset_revisions r WHERE r.asset_id = %s "
                "AND repo_key = 'r1'",
                self.hidden,
            )
            await self.code.execute(
                "UPDATE code_index_snapshots SET files = files + 1 WHERE repo_key = 'r1'"
            )
        else:
            await self.code.execute(
                "UPDATE code_index_files SET asset_id = r.asset_id, revision_id = r.id "
                "FROM asset_revisions r WHERE r.asset_id = %s AND code_index_files.asset_id = %s",
                self.hidden,
                self.assets[FILES // 2],
            )


Change = Callable[[Changing], Awaitable[None]]
# The places of the read of the manifests and of the last set read.
MANIFEST_READ, LAST_SET_READ = 2, 3
CHANGES: dict[str, tuple[int, Change]] = {
    "all revoked before the manifests": (MANIFEST_READ, lambda one: one.grant(*one.assets)),
    "the first revoked before the manifests": (MANIFEST_READ, lambda one: one.grant(one.assets[0])),
    "the first deleted before the manifests": (
        MANIFEST_READ,
        lambda one: one.delete(one.assets[0]),
    ),
    "the manifests rewritten": (MANIFEST_READ, lambda one: one.rewrite(add=False)),
    "a hidden file added": (MANIFEST_READ, lambda one: one.rewrite(add=True)),
    "a later one revoked": (LAST_SET_READ, lambda one: one.grant(one.assets[FILES // 2])),
    "the first revoked": (LAST_SET_READ, lambda one: one.grant(one.assets[0])),
    "a later one deleted": (LAST_SET_READ, lambda one: one.delete(one.assets[FILES // 2])),
    "the first deleted": (LAST_SET_READ, lambda one: one.delete(one.assets[0])),
}


@pytest.mark.parametrize("case", CHANGES)
async def test_a_change_between_the_reads_shows_nothing_hidden(code: CodeWorld, case: str) -> None:
    """A second connection changes the catalog ahead of one statement. The repository is left out,
    and the one beside it is not."""
    source = await code.source()
    made = await repository(code, source, 1, FILES)
    await repository(code, source, 2, FILES)
    waiting = item(source, BOB)
    async with code.connect() as conn:
        await add(conn, [waiting])
    changing = Changing(code, list(made.assets.values()), waiting.id)
    place, change = CHANGES[case]
    names = [c.repository_name(source, repo) for repo in (1, 2)]
    # The change is made through connections of the world as it was.
    changing.code = copy(code)
    watched = watch(code)
    tapped = serving(source, 1, 2)
    await code.find("needle", source, transport=tapped)
    assert asked(tapped) == names

    watched.sent.clear()
    watched.before[place] = lambda: change(changing)
    tapped = serving(source, 1, 2)
    await code.find("needle", source, transport=tapped)
    assert watched.before == {}
    assert [one.kind for one in watched.selection] == SELECTION
    assert asked(tapped) == names[1:]
    assert not any(names[0] in done.request["Q"] for done in tapped.exchanges)


@pytest.mark.parametrize("place", [MANIFEST_READ, LAST_SET_READ])
async def test_access_granted_between_the_reads_counts_from_the_next_search(
    code: CodeWorld, place: int
) -> None:
    source = await code.source()
    made = await repository(code, source, 1, FILES, {0})
    changing = Changing(copy(code), list(made.assets.values()), made.first)
    watched = watch(code)
    watched.before[place] = lambda: changing.grant(made.first, to=ALICE)
    tapped = serving(source, 1)
    assert await code.find("needle", source, transport=tapped) == EMPTY
    assert (watched.before, tapped.exchanges) == ({}, [])
    await code.find("needle", source, transport=tapped)
    assert asked(tapped) == [c.repository_name(source, 1)]


# --- criterion 5: the same statements ------------------------------------------------------------


async def test_the_same_statements_are_sent_whatever_the_sources_hold(code: CodeWorld) -> None:
    empty, hidden, part, mine = [await code.source() for _ in range(4)]
    await repository(code, hidden, 1, FILES, range(FILES + 1))
    await repository(code, part, 1, FILES, {FILES // 2})
    await repository(code, mine, 1, FILES)
    watched = watch(code)
    for scope in ((empty,), (hidden,), (part,), (mine,), (empty, hidden, part, mine)):
        watched.sent.clear()
        await code.find("needle", *scope, transport=c.scripted())
        assert [one.kind for one in watched.sent] == SELECTION, scope
