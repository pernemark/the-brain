"""Which repositories Zoekt's list is asked about, and which snapshot is searched (M08-24 criteria 2
and 3): only what the caller may read in full, from the catalog alone. A scripted Zoekt; real
PostgreSQL and Git mirrors; synthetic data only.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import httpx
import pytest
from psycopg.pq import Format

from brain.search import code_manifest as manifest
from brain.search import zoekt_client
from brain.search.code_results import CodeResults
from tests.permissions.leak.harness import serialise
from tests.permissions.test_set_visibility_binary import Kept
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld
from tests.search.support import ALICE, BOB
from tests.search.test_code_index_groups import kind, named
from tests.search.test_code_search_sets import Zoekt, repository

pytestmark = pytest.mark.anyio

EMPTY = CodeResults((), False, None)


# --- criterion 2: a hidden repository beside his own ---------------------------------------------

# Readable: 5, 6 and 7 are indexed, 8 is not. The names of the hidden ones sort before them.
MINE = {5: "ab", 6: "cde", 7: "fg"}
WAITING = 8
HIDDEN = {1: "wholly hidden", 2: "hidden in part", 3: "without a row"}


async def served_by(code: CodeWorld, source: UUID, repos: dict[int, str]) -> Zoekt:
    """A Zoekt with these repositories at their newest snapshots."""
    held = {}
    for repo, letters in repos.items():
        snapshot = await code.newest(source, repo)
        assert snapshot is not None
        held[c.repository_name(source, repo)] = (snapshot, [f"{one}.txt" for one in letters])
    return Zoekt(held)


async def test_a_hidden_repository_changes_no_request(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    for repo, letters in MINE.items():
        await repository(code, source, repo, letters)
    await code.run(source, c.scripted())
    await repository(code, source, WAITING, "x")  # after the job: it has no manifest
    monkeypatch.setattr(zoekt_client, "GROUP", 2)
    monkeypatch.setattr(zoekt_client, "CANDIDATE_BUDGET", 2)

    async def searched(zoekt: Zoekt) -> list[Any]:
        """For the group size of step 1 that ``GROUP`` has, and for one where the bound on all
        candidates cuts what its requests give: the answer, and every request."""
        found: list[Any] = []
        for size in (2, 1):
            monkeypatch.setattr(zoekt_client, "NAMES_GROUP", size)
            zoekt.tapped.exchanges.clear()
            found.append(serialise(await code.find("needle", source, transport=zoekt.tapped)))
            found.append([(done.path, done.sent) for done in zoekt.tapped.exchanges])
        return found

    async def groups(zoekt: Zoekt, query_kind: str) -> list[int]:
        sent = [done.request["Q"] for done in zoekt.tapped.exchanges]
        return [len(named(one)) for one in sent if kind(one) == query_kind]

    zoekt = await served_by(code, source, MINE)
    before = await searched(zoekt)
    assert await groups(zoekt, "list") == [2, 1]
    assert await groups(zoekt, "names") == [1, 1, 1]
    assert await groups(zoekt, "lines") == [1] * 4  # of 2, 2 and 2 candidates: the bound is 4

    await repository(code, source, 1, "xy", BOB)
    await repository(code, source, 2, "x")
    await code.add(source, 2, b"y.txt", b"needle y\n", principals=(BOB,))
    await code.mirror(source, 2, {b"y.txt": b"needle y\n"})
    await repository(code, source, 3, "xy")
    hidden = [c.repository_name(source, repo) for repo in HIDDEN]
    # The job makes a manifest for the waiting one too: that is not part of this test.
    await code.run(source, c.scripted())
    await code.execute("DELETE FROM code_index_snapshots WHERE repo_key = %s", f"r{WAITING}")
    await code.execute("DELETE FROM code_index_files WHERE repo_key = 'r3' AND path = 'y.txt'")
    assert sorted(c.repository_name(source, repo) for repo in MINE)[0] > max(hidden)
    kept = await code.rows("SELECT DISTINCT repo_key FROM code_index_snapshots")
    assert {row[0] for row in kept} == {f"r{repo}" for repo in [*MINE, *HIDDEN]}

    zoekt = await served_by(code, source, MINE | dict.fromkeys(HIDDEN, "xy"))
    assert await searched(zoekt) == before
    # Every request that names a hidden one fails, whichever it is.
    answered = zoekt.handle

    def failing(request: httpx.Request) -> httpx.Response:
        query = json.loads(request.content)["Q"]
        return httpx.Response(503) if any(one in query for one in hidden) else answered(request)

    zoekt.tapped.inner = httpx.MockTransport(failing)
    assert await searched(zoekt) == before


# --- criterion 3: two snapshots ------------------------------------------------------------------

OLD, NEW, UNKNOWN = "a" * 64, "b" * 64, "c" * 64


async def two_snapshots(code: CodeWorld, source: UUID) -> dict[str, UUID]:
    """A repository with two manifests: ``both.txt`` is in each, ``old.txt`` in the older one
    only and ``new.txt`` in the newer one only. Every file is live and granted to alice."""
    made = {}
    for name in ("both", "old", "new"):
        path = f"{name}.txt".encode()
        made[name] = await code.add(source, 1, path, b"needle\n", full="acme/r1")
    async with code.connect() as conn:
        files = await manifest.live_files(conn, source, "r1")
        for snapshot, beside in ((OLD, "new.txt"), (NEW, "old.txt")):
            held = [file for file in files if file.name != beside]
            assert len(held) == 2
            await manifest.write(conn, source, "r1", snapshot, held)
    assert await code.newest(source, 1) == NEW
    return made


async def test_the_served_snapshot_is_searched_exactly_when_it_is_readable(
    code: CodeWorld,
) -> None:
    source = await code.source()
    made = await two_snapshots(code, source)
    name = c.repository_name(source, 1)
    files = {OLD: ["both.txt", "old.txt"], NEW: ["both.txt", "new.txt"]}
    served = {"older": [OLD], "newer": [NEW], "both": [OLD, NEW], "unknown": [UNKNOWN]}

    for readable in ({OLD, NEW}, {OLD}, {NEW}, set[str]()):
        for snapshot, file in ((OLD, "old"), (NEW, "new")):
            await code.grant(made[file], (ALICE if snapshot in readable else BOB,))
        for case, snapshots in served.items():
            where = f"{case}, {sorted(one[0] for one in readable)}"
            listed = c.listing({})
            for one in snapshots:
                listed["List"]["Repos"] += c.listing({name: one})["List"]["Repos"]
            offered = c.answer(
                *[c.file_match(name, one, path) for one, held in files.items() for path in held]
            )

            def handle(
                request: httpx.Request, listed: Any = listed, offered: Any = offered
            ) -> httpx.Response:
                return httpx.Response(200, json=listed if "/list" in request.url.path else offered)

            tapped = q.Tapped(handle)
            found = await code.find("needle", source, transport=tapped)
            assert len(tapped.of("/api/list")) == (1 if readable else 0), where
            names = [
                done.request["Q"]
                for done in tapped.of("/api/search")
                if kind(done.request["Q"]) == "names"
            ]
            if len(snapshots) == 1 and snapshots[0] in readable:
                (snapshot,) = snapshots
                assert len(names) == 1, where
                assert names[0].endswith(f"(branch:{snapshot}))"), where
                # Exactly the files of that snapshot, though Zoekt offers those of both.
                assert sorted(hit.asset.path for hit in found.hits) == [
                    f"acme/r1/{path}" for path in files[snapshot]
                ], where
            else:
                assert (names, found) == ([], EMPTY), where


# --- the manifests are read in pieces ------------------------------------------------------------


async def kept(conn: Any, *sources: UUID) -> list[manifest.SnapshotKey]:
    """Every snapshot of the sources: none here has as many files as the bound."""
    return list(await manifest.first_files(conn, {str(source) for source in sources}, 9))


async def test_the_manifests_are_read_in_pieces(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over two sources and two snapshots of one repository, whatever the size of a piece. A
    manifest that lost its one row still takes its place in a piece, and is left out. So are both
    snapshots of a repository that share a path without an archive name."""
    first, second, other = [await code.source() for _ in range(3)]
    for source in (first, second):
        await two_snapshots(code, source)
    for source, repo in ((first, 2), (first, 3), (second, 2), (other, 1)):
        await repository(code, source, repo, "a")
        async with code.connect() as conn:
            held = await manifest.live_files(conn, source, f"r{repo}")
            await manifest.write(conn, source, f"r{repo}", UNKNOWN, held)
    await code.execute(
        "DELETE FROM code_index_files WHERE source_id = %s AND repo_key = 'r2'", first
    )
    await repository(code, first, 4, "ab")
    async with code.connect() as conn:
        held = await manifest.live_files(conn, first, "r4")
        for snapshot in (OLD, NEW):
            await manifest.write(conn, first, "r4", snapshot, held)
    await code.execute(
        "UPDATE code_index_files SET path = '%%2E%%2E/b' WHERE source_id = %s AND repo_key = 'r4' "
        "AND path = 'b.txt'",
        first,
    )
    keys = {
        manifest.SnapshotKey(source, *rest)
        for source in (first, second)
        for rest in (("r1", OLD), ("r1", NEW), ("r3" if source == first else "r2", UNKNOWN))
    }
    for size in (1, 2, 3, 9, 10, 500):
        monkeypatch.setattr(manifest, "MAX_SNAPSHOTS", size)
        async with code.connect() as conn:
            found = await manifest.complete(conn, await kept(conn, first, second))
            assert await manifest.complete(conn, await kept(conn, other)) != {}
            assert await manifest.complete(conn, []) == {}
        assert set(found) == keys, size
        assert {len(held) for key, held in found.items() if key.repo_key == "r1"} == {2}, size


async def test_both_reads_of_the_manifests_come_in_binary_form(code: CodeWorld) -> None:
    """They move an id for every file (M08-28 decision 3)."""
    source = await code.source()
    await repository(code, source, 1, "ab")
    await code.run(source, c.scripted())
    async with code.connect() as conn:
        watched: Any = Kept(conn)
        held = await manifest.complete(watched, await kept(watched, source))
    assert [len(assets) for assets in held.values()] == [2]
    assert watched.formats == [Format.BINARY, Format.BINARY]
