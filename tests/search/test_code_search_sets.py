"""The selection of code search by whole sets, and the manifest rows read for the candidates only
(M08-16 criteria 7 and 8). A scripted Zoekt that searches the repositories a request names; real
PostgreSQL and Git mirrors; synthetic data only."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from brain.permissions.hit_verification import Hit, verify_hits
from brain.search import code_manifest as manifest
from brain.search import code_search, zoekt_client
from brain.search import zoekt_query_policy as query
from brain.search.code_items_policy import snapshot_id
from brain.search.code_results import CodeResults
from tests.permissions.leak.harness import serialise
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld
from tests.search.support import ALICE, BOB
from tests.search.test_code_index_groups import kind, named

pytestmark = pytest.mark.anyio

EMPTY = CodeResults((), False, None)
# Files of the readable repositories 1 to 5. No two of a group of 2 hold more than 3.
FILES = {1: "ab", 2: "c", 3: "d", 4: "ef", 5: "gh"}
CANDIDATES = 8
# Their names sort between those of the readable ones.
HIDDEN = (11, 12, 21, 31, 41)


class Zoekt:
    """Serves ``held``, by name the snapshot and the files. A search finds every file of the
    repositories it names, and its lines are the file's name."""

    def __init__(self, held: dict[str, tuple[str, list[str]]]) -> None:
        self.held = held
        self.tapped = q.Tapped(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        names = [name for name in named(body["Q"]) if name in self.held]
        if request.url.path == "/api/list":
            return self.answer(c.listing({name: self.held[name][0] for name in names}))
        files = [
            c.file_match(
                name, self.held[name][0], file, c.chunk(f"needle {file}\n".encode(errors="replace"))
            )
            for name in names
            for file in self.held[name][1]
            if kind(body["Q"]) == "names"
            or body["Q"] == query.lines_query("needle", name, self.held[name][0], file)
        ]
        return self.answer(c.answer(*files[: body["Opts"]["MaxDocDisplayCount"]]))

    @staticmethod
    def answer(body: dict[str, Any]) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(body))

    def searches(self) -> list[bytes]:
        return [done.sent for done in self.tapped.of("/api/search")]


async def repository(
    code: CodeWorld, source: UUID, repo: int, files: str, *principals: str
) -> dict[str, UUID]:
    made = await code.repository(
        source,
        repo,
        {f"{file}.txt".encode(): f"needle {file}\n".encode() for file in files},
        full=f"acme/r{repo}",
        principals=principals or (ALICE,),
    )
    return {path.decode(): asset for path, asset in made.items()}


async def zoekt_of(code: CodeWorld, source: UUID, files: dict[int, str]) -> Zoekt:
    return Zoekt(
        {
            c.repository_name(source, repo): (
                await code.newest(source, repo) or "",
                [f"{file}.txt" for file in letters],
            )
            for repo, letters in files.items()
        }
    )


class Reads:
    """The statements that read manifest rows: how many paths each asked for, and how many rows it
    gave."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.paths: list[int] = []
        self.rows: list[int] = []
        self.whole = 0
        execute = psycopg.AsyncConnection.execute

        async def spy(conn: Any, sql: Any, params: Any = None, **options: Any) -> Any:
            cursor = await execute(conn, sql, params, **options)
            text = sql.decode() if isinstance(sql, bytes) else str(sql)
            if "code_index_files" in text and "array_agg" in text:
                self.whole += 1
            elif "code_index_files" in text and "LATERAL" not in text:  # not the first files
                self.paths.append(len(params[3]))
                self.rows.append(cursor.rowcount)
            return cursor

        monkeypatch.setattr(psycopg.AsyncConnection, "execute", spy)


# --- criterion 8: groups and pieces --------------------------------------------------------------


async def test_groups_and_pieces_do_not_change_the_answer(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    for repo, files in FILES.items():
        await repository(code, source, repo, files)
    await code.run(source, c.scripted())
    zoekt = await zoekt_of(code, source, FILES)

    async def answers(served: Zoekt) -> list[str]:
        return [
            serialise(await code.find("needle", source, limit=limit, transport=served.tapped))
            for limit in (3, CANDIDATES - 1, CANDIDATES, 50)
        ]

    whole = await answers(zoekt)
    found = await code.find("needle", source, transport=zoekt.tapped)
    assert (len(found.hits), found.more) == (CANDIDATES, False)
    assert (await code.find("needle", source, limit=7, transport=zoekt.tapped)).more

    monkeypatch.setattr(zoekt_client, "GROUP", 2)
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 2)
    monkeypatch.setattr(zoekt_client, "CANDIDATE_BUDGET", 3)
    monkeypatch.setattr(manifest, "MAX_PATHS", 4)
    zoekt = await zoekt_of(code, source, FILES)
    with monkeypatch.context() as patch:
        reads = Reads(patch)
        assert await answers(zoekt) == whole
    assert reads.whole == 4
    assert reads.paths == reads.rows == [4, 4] * 4
    before = zoekt.searches()
    assert [len(named(json.loads(sent)["Q"])) for sent in before[:4]] == [2, 2, 1, 1]

    # Hidden repositories between them, which Zoekt serves too: nothing of a search changes.
    for repo in HIDDEN:
        await repository(code, source, repo, "xy", BOB)
    await code.run(source, c.scripted())
    zoekt = await zoekt_of(code, source, FILES | dict.fromkeys(HIDDEN, "xy"))
    ordered = sorted(zoekt.held)
    readable = [ordered.index(c.repository_name(source, repo)) for repo in FILES]
    assert readable == [0, 3, 5, 7, 9]
    assert await answers(zoekt) == whole
    assert zoekt.searches() == before


async def test_only_the_paths_offered_are_read(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    made = await repository(code, source, 1, "abcdefgh")
    await code.run(source, c.scripted())
    zoekt = await zoekt_of(code, source, {1: "bd"})
    reads = Reads(monkeypatch)
    found = await code.find("needle", source, transport=zoekt.tapped)
    assert {hit.asset.id for hit in found.hits} == {made["b.txt"], made["d.txt"]}
    assert (reads.whole, reads.paths, reads.rows) == (1, [2], [2])


async def test_a_file_offered_twice_is_read_and_found_once(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    made = await repository(code, source, 1, "ab")
    await code.run(source, c.scripted())
    zoekt = await zoekt_of(code, source, {1: "aab"})
    reads = Reads(monkeypatch)
    found = await code.find("needle", source, transport=zoekt.tapped)
    assert sorted(hit.asset.id for hit in found.hits) == sorted(made.values())
    assert reads.paths == [2]


# --- criterion 8: what is not asked, and names ---------------------------------------------------


async def test_a_path_without_an_archive_name_is_not_asked(code: CodeWorld) -> None:
    source = await code.source()
    await repository(code, source, 1, "ab")
    await repository(code, source, 2, "c")
    await code.run(source, c.scripted())
    for path in ("%FF", "%2E%2E/b", "%zz", "a//b"):
        await code.execute(
            "UPDATE code_index_files SET path = %s WHERE path <> 'c.txt' AND path <> 'a.txt'", path
        )
        zoekt = await zoekt_of(code, source, {1: "a", 2: "c"})
        found = await code.find("needle", source, transport=zoekt.tapped)
        assert [hit.asset.path for hit in found.hits] == ["acme/r2/c.txt"], path
        asked = [named(json.loads(sent)["Q"]) for sent in zoekt.searches()]
        assert asked == [[c.repository_name(source, 2)]] * 2, path


async def test_a_file_name_that_is_not_text_drops_its_candidate_only(
    code: CodeWorld, caplog: pytest.LogCaptureFixture
) -> None:
    source = await code.source()
    made = await repository(code, source, 1, "ab")
    await code.run(source, c.scripted())
    zoekt = await zoekt_of(code, source, {1: "ab"})
    ((snapshot, files),) = zoekt.held.values()
    names = [f"{files[0]}\ud800", "LEAK-CANARY-\udfff", files[0], "\ud83d.txt", "nul\x00.txt"]
    zoekt.held = {c.repository_name(source, 1): (snapshot, names)}
    caplog.set_level(logging.DEBUG)
    found = await code.find("needle", source, transport=zoekt.tapped)
    assert [hit.asset.id for hit in found.hits] == [made["a.txt"]]
    assert "LEAK-CANARY" not in caplog.text + repr(found)
    zoekt.held = {c.repository_name(source, 1): (snapshot, names[:2])}
    assert await code.find("needle", source, transport=zoekt.tapped) == EMPTY


# --- criterion 7: changes during a search --------------------------------------------------------


def after_the_names(code: CodeWorld, zoekt: Zoekt, act: Callable[[Any], None]) -> list[str]:
    """Run ``act`` on another connection once Zoekt has answered with names: after the selection,
    before the manifest rows and the verification."""
    done: list[str] = []

    def hook(exchange: q.Exchange) -> None:
        if exchange.path == "/api/search" and not done:
            done.append("ran")
            with psycopg.connect(code.connect.url) as conn:
                act(conn)

    zoekt.tapped.after = hook
    return done


async def test_access_revoked_after_the_selection(code: CodeWorld) -> None:
    source = await code.source()
    made = await repository(code, source, 1, "ab")
    await code.run(source, c.scripted())
    zoekt = await zoekt_of(code, source, {1: "ab"})

    def revoke(conn: Any) -> None:
        conn.execute(
            "WITH e AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
            "VALUES (%s, 'known', ARRAY[%s], now()) RETURNING id, asset_id) "
            "UPDATE assets SET current_evidence_id = e.id FROM e WHERE assets.id = e.asset_id",
            (made["a.txt"], BOB),
        )

    done = after_the_names(code, zoekt, revoke)
    found = await code.find("needle", source, transport=zoekt.tapped)
    assert done == ["ran"]
    assert [hit.asset.id for hit in found.hits] == [made["b.txt"]]
    assert len(zoekt.searches()) == 2  # no lines are asked of the other


@pytest.mark.parametrize("principal", [ALICE, BOB])
async def test_a_manifest_rewritten_after_the_selection(code: CodeWorld, principal: str) -> None:
    """The file's asset goes and another one takes its place, with the same content: the manifest
    of the same snapshot then names the new asset, which is decided for itself."""
    source = await code.source()
    made = await repository(code, source, 1, "ab")
    await code.run(source, c.scripted())
    snapshot = await code.newest(source, 1)
    zoekt = await zoekt_of(code, source, {1: "ab"})
    # The replacement waits under an external id of another repository.
    new = await code.add(source, 9, b"a.txt", b"needle a\n", principals=(principal,))

    def replace(conn: Any) -> None:
        old = made["a.txt"]
        ((external_id, path),) = conn.execute(
            "SELECT external_id, path FROM assets WHERE id = %s", (old,)
        ).fetchall()
        conn.execute(
            "UPDATE assets SET external_id = 'gone', deleted_at = now() WHERE id = %s", (old,)
        )
        conn.execute(
            "UPDATE assets SET external_id = %s, path = %s WHERE id = %s", (external_id, path, new)
        )
        conn.execute(
            "UPDATE code_index_files SET asset_id = a.id, revision_id = a.current_revision_id "
            "FROM assets a WHERE a.id = %s AND asset_id = %s",
            (new, old),
        )

    done = after_the_names(code, zoekt, replace)
    found = await code.find("needle", source, transport=zoekt.tapped)
    assert done == ["ran"]
    # It is what the job would write now: the same snapshot.
    async with code.connect() as conn:
        assert snapshot_id(await manifest.live_files(conn, source, "r1")) == snapshot
    shown = {hit.asset.id: (hit.asset.path, hit.lines[0].text) for hit in found.hits}
    expected = {made["b.txt"]: ("acme/r1/b.txt", "needle b.txt")}
    if principal == ALICE:
        expected[new] = ("acme/r1/a.txt", "needle a.txt")
    assert shown == expected


async def test_a_manifest_deleted_after_the_selection(code: CodeWorld) -> None:
    source = await code.source()
    await repository(code, source, 1, "ab")
    other = await repository(code, source, 2, "c")
    await code.run(source, c.scripted())
    zoekt = await zoekt_of(code, source, {1: "ab", 2: "c"})

    def forget(conn: Any) -> None:
        conn.execute("DELETE FROM code_index_snapshots WHERE repo_key = 'r1'")

    done = after_the_names(code, zoekt, forget)
    found = await code.find("needle", source, transport=zoekt.tapped)
    assert done == ["ran"]
    assert [hit.asset.id for hit in found.hits] == [other["c.txt"]]


async def test_the_selection_calls_no_hit_verification(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only candidates reach ``verify_hits``, each once and at the revision archived."""
    source = await code.source()
    made = await repository(code, source, 1, "abcd")
    await code.run(source, c.scripted())
    seen: list[Hit[Any]] = []

    async def spy(conn: Any, subject: Any, scope: Any, hits: Any, **values: Any) -> Any:
        seen.extend(hits)
        return await verify_hits(conn, subject, scope, hits, **values)

    monkeypatch.setattr(code_search, "verify_hits", spy)
    zoekt = await zoekt_of(code, source, {1: "ac"})
    await code.find("needle", source, transport=zoekt.tapped)
    rows = await code.rows("SELECT asset_id, revision_id FROM code_index_files")
    archived = {UUID(str(asset)): revision for asset, revision in rows}
    offered = [made["a.txt"], made["c.txt"]]
    assert [(hit.asset_id, hit.revision_id) for hit in seen] == [
        (asset, archived[asset]) for asset in offered
    ]
