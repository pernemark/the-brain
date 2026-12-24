"""Step 1 of a code search: the form of its query, its groups and the bound on its candidates
(M08-22 criteria 3, 5, 6 and 7). A scripted Zoekt, and the real one where the files found are
compared; synthetic data only."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.config import Settings
from brain.search import code_search, zoekt_client
from brain.search import zoekt_answer_calc as answers
from brain.search import zoekt_query_policy as query
from brain.testing import services
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_bulk import spool_archive
from tests.search.code_support import CodeWorld
from tests.search.test_code_index_groups import kind, named
from tests.search.test_code_search_sets import FILES, repository, zoekt_of

pytestmark = pytest.mark.anyio

SOURCE = UUID(int=7)


def names(count: int) -> dict[str, str]:
    """``count`` repositories by name, in the order of their names, each with its own snapshot."""
    made = sorted(c.repository_name(SOURCE, repo) for repo in range(1, count + 1))
    return {name: f"{index:064x}" for index, name in enumerate(made, 1)}


def scripted_client(handler: Any) -> tuple[zoekt_client.ZoektClient, q.Tapped]:
    tapped = q.Tapped(handler)
    return zoekt_client.ZoektClient(Settings(zoekt_url="http://127.0.0.1:1"), tapped), tapped


# --- criterion 6: groups -------------------------------------------------------------------------


async def test_each_repository_is_named_once_with_its_own_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 2)
    monkeypatch.setattr(zoekt_client, "GROUP", 3)
    asked = names(7)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/list":
            return httpx.Response(200, json=c.listing({}))
        return httpx.Response(200, json=c.answer())

    client, tapped = scripted_client(handle)
    await client.candidates("needle", asked)
    seen: Counter[str] = Counter()
    for done in tapped.exchanges:
        sent = done.request["Q"]
        part = named(sent)
        assert 1 <= len(part) <= 2
        seen.update(part)
        assert sorted(re.findall(r"branch:([0-9a-f]{64})", sent)) == sorted(
            asked[name] for name in part
        )
    assert seen == Counter(list(asked))
    tapped.exchanges.clear()
    await client.served(asked)
    await client.aclose()
    assert [len(named(done.request["Q"])) for done in tapped.exchanges] == [3, 3, 1]


# --- criterion 7: the bound ----------------------------------------------------------------------


def files(group: int, count: int) -> list[answers.FileMatch]:
    return [answers.FileMatch(f"g{group}", "v", f"{place:03d}") for place in range(count)]


def places(found: list[answers.FileMatch]) -> dict[str, list[int]]:
    kept: dict[str, list[int]] = {}
    for one in found:
        kept.setdefault(one.repository, []).append(int(one.name))
    return {name: sorted(held) for name, held in kept.items()}


@pytest.mark.parametrize(
    ("counts", "bound", "expected"),
    [
        ([3, 1, 2], 7, [3, 1, 2]),
        ([3, 1, 2], 6, [3, 1, 2]),
        ([2, 2, 3], 6, [2, 2, 2]),  # one more than the bound
        ([500, 0, 0], 500, [500, 0, 0]),
        ([500, 500, 500], 600, [200, 200, 200]),
        ([1, 500, 2], 9, [1, 6, 2]),
        ([], 5, []),
    ],
)
def test_the_bound_takes_by_place(counts: list[int], bound: int, expected: list[int]) -> None:
    groups = [files(group, count) for group, count in enumerate(counts)]
    found = answers.by_place(groups, bound)
    wanted = {f"g{group}": list(range(kept)) for group, kept in enumerate(expected) if kept}
    assert places(found) == wanted
    assert places(answers.by_place(groups[::-1], bound)) == wanted  # no tie in these cases


def test_only_the_last_place_goes_to_the_group_that_comes_first() -> None:
    groups = [files(1, 3), files(2, 3), files(3, 3)]
    assert places(answers.by_place(groups, 4)) == {"g1": [0, 1], "g2": [0], "g3": [0]}
    assert places(answers.by_place(groups[::-1], 4)) == {"g3": [0, 1], "g2": [0], "g1": [0]}


def full(request: httpx.Request) -> httpx.Response:
    """Every request answers with as many files as it may, all of its first repository."""
    body = json.loads(request.content)
    name = named(body["Q"])[0]
    snapshot = re.findall(r"branch:([0-9a-f]{64})", body["Q"])
    version = f"{int(name.rsplit('-r', 1)[1]):064x}"
    assert snapshot
    count = body["Opts"]["MaxDocDisplayCount"]
    found = [c.file_match(name, version, f"f{n}") for n in range(count)]
    return httpx.Response(200, json=c.answer(*found))


@pytest.mark.parametrize(("count", "bound"), [(500, 500), (501, 1000), (1001, 1500)])
async def test_the_bound_is_500_for_each_500_repositories_begun(count: int, bound: int) -> None:
    made = {c.repository_name(SOURCE, n): f"{n:064x}" for n in range(1, count + 1)}
    client, tapped = scripted_client(full)
    found = await client.candidates("needle", made)
    await client.aclose()
    assert len(found) == bound
    # Every group keeps as many as any other, the best placed.
    kept = Counter(one.repository for one in found)
    assert len(kept) == len(tapped.exchanges)
    assert max(kept.values()) - min(kept.values()) <= 1


async def test_one_group_may_hold_them_all(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 2)
    asked = names(7)
    first = min(asked)

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if first not in body["Q"]:
            return httpx.Response(200, json=c.answer())
        count = body["Opts"]["MaxDocDisplayCount"]
        found = [c.file_match(first, asked[first], f"f{n}") for n in range(count)]
        # A match of another snapshot is dropped before the bound, not counted against it.
        return httpx.Response(200, json=c.answer(c.file_match(first, "0" * 64, "old"), *found))

    client, _ = scripted_client(handle)
    found = await client.candidates("needle", asked)
    await client.aclose()
    assert [one.version for one in found] == [asked[first]] * 499  # the old one took one of 500


async def test_the_candidates_of_a_search_are_taken_by_place(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await code.source()
    for repo, letters in FILES.items():
        await repository(code, source, repo, letters)
    await code.run(source, c.scripted())
    zoekt = await zoekt_of(code, source, FILES)
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 2)

    async def paths(budget: int) -> list[str]:
        monkeypatch.setattr(zoekt_client, "CANDIDATE_BUDGET", budget)
        client = zoekt_client.ZoektClient(code.settings(), zoekt.tapped)
        async with code.connect() as conn:
            found = await code_search.code_candidates(
                conn,
                q.alice(),
                q.scope(q.alice(), source),
                "needle",
                freshness=q.DAY,
                client=client,
            )
        await client.aclose()
        return sorted(one.file.name.removesuffix(".txt") for one in found.ranked)

    # The groups of step 1 hold a b c, d e f and g h.
    assert await paths(8) == list("abcdefgh")
    assert await paths(4) == list("abdg")
    assert [kind(done.request["Q"]) for done in zoekt.tapped.of("/api/search")] == ["names"] * 6


# --- criteria 3 and 5: the real Zoekt ------------------------------------------------------------

ATOM = 'r:.* or type:file "x"'
# By mirror key, the files of its one shard or of its two.
SHARDS: dict[int, list[dict[str, bytes]]] = {
    1: [{"a.txt": b"a needle here\n", "onlypath.txt": b"nothing\n"}],
    2: [{"b.txt": b"a Needle here\n"}, {"second/onlypath.py": b"a NEEDLE and a needle\n"}],
    3: [{"c.txt": f"says {ATOM} today\n".encode()}],
    4: [{"new.txt": b"a needle now\n"}],
    5: [{"e.txt": b"haystack only\n"}],
}
OLD = {"gone.txt": f"a needle, a Needle, onlypath and {ATOM}\n".encode()}
TEXTS = ["needle", "Needle", "NEEDLE", "onlypath", ATOM, "a needle here", "absent text"]


def old_form(text: str, asked: dict[str, str]) -> str:
    """The query of step 1 before M08-22: the names inside the type."""
    repositories = "|".join(sorted(asked))
    branches = " or ".join(f"branch:{snapshot}" for snapshot in sorted(set(asked.values())))
    return f"type:filename {query.literal(text)} case:auto r:^({repositories})$ ({branches})"


async def serve(zoekt: CodeWorld) -> dict[str, str]:
    """Index :data:`SHARDS` and give each repository its snapshot; the fourth also keeps a shard
    of an older one."""
    source = await zoekt.source()
    index = Path(services.require(services.ZOEKT_INDEX_DIR))
    asked: dict[str, str] = {}
    for repo, parts in SHARDS.items():
        name = c.repository_name(source, repo)
        snapshot = f"{repo}" * 64
        extra = [(OLD, "0" * 64)] if repo == 4 else [(part, snapshot) for part in parts[:-1]]
        kept: list[Path] = []
        for held, version in extra:
            await spool_archive(zoekt, name, version, held)
            await until_listed(zoekt, source, repo, {version})
            (shard,) = index.glob(f"{name}_v*.00000.zoekt")
            kept.append(shutil.copyfile(shard, zoekt.tmp / f"{repo}.zoekt"))
        await spool_archive(zoekt, name, snapshot, parts[-1])
        await until_listed(zoekt, source, repo, {snapshot})
        for copy in kept:
            (shard,) = index.glob(f"{name}_v*.00000.zoekt")
            second = shard.with_name(shard.name.replace(".00000.", ".00001."))
            shutil.copyfile(copy, second.with_suffix(".tmp")).rename(second)
            await until_two(zoekt, name)  # the list names only one version of two shards
        asked[name] = snapshot
    return asked


async def until_listed(zoekt: CodeWorld, source: UUID, repo: int, versions: set[str]) -> None:
    async with asyncio.timeout(60):
        while zoekt.requests(source) or (await zoekt.served(source)).get(f"r{repo}") != frozenset(
            versions
        ):
            await asyncio.sleep(0.2)


async def until_two(zoekt: CodeWorld, name: str) -> None:
    """Wait until Zoekt holds both shards of a repository."""
    async with asyncio.timeout(60), httpx.AsyncClient(base_url=zoekt.zoekt_url) as client:
        while True:
            answer = (await client.post("/api/list", json={"Q": f"r:^{name}$"})).json()
            if answer["List"]["Stats"]["Shards"] == 2:
                return
            await asyncio.sleep(0.2)


async def searched(zoekt: CodeWorld, asked: str) -> bytes:
    async with httpx.AsyncClient(base_url=zoekt.zoekt_url, trust_env=False) as client:
        body = {"Q": asked, "Opts": zoekt_client._options(zoekt_client.CANDIDATE_BUDGET)}
        return (await client.post("/api/search", json=body)).raise_for_status().content


def found_files(answer: bytes) -> set[tuple[str, str, str]]:
    matches = answers.file_matches(json.loads(answer), zoekt_client.CANDIDATE_BUDGET)
    return {(one.repository, one.version, one.name) for one in matches}


async def test_the_new_form_finds_the_same_files_and_no_content(zoekt: CodeWorld) -> None:
    asked = await serve(zoekt)
    first, second, third, fourth, _ = asked
    expected: dict[str, set[tuple[str, str]]] = {
        "needle": {
            (first, "a.txt"),
            (second, "b.txt"),
            (second, "second/onlypath.py"),
            (fourth, "new.txt"),
        },
        "Needle": {(second, "b.txt")},
        "NEEDLE": {(second, "second/onlypath.py")},
        "onlypath": {(first, "onlypath.txt"), (second, "second/onlypath.py")},
        ATOM: {(third, "c.txt")},
        "a needle here": {(first, "a.txt"), (second, "b.txt")},
        "absent text": set(),
    }
    # The old shard is served: asked for its own snapshot, its file is found.
    stale = await searched(zoekt, query.names_query("needle", {fourth: "0" * 64}))
    assert found_files(stale) == {(fourth, "0" * 64, "gone.txt")}
    lines = [
        line
        for parts in [*SHARDS.values(), [OLD]]
        for part in parts
        for body in part.values()
        for line in body.splitlines()
    ]
    for text in TEXTS:
        answer = await searched(zoekt, query.names_query(text, asked))
        before = found_files(await searched(zoekt, old_form(text, asked)))
        assert found_files(answer) == before, text
        assert before == {(name, asked[name], path) for name, path in expected[text]}, text
        # Names only (criterion 5): no byte of a line, plain or encoded, and no other match.
        for line in lines:
            assert line not in answer
            assert base64.b64encode(line)[:-4] not in answer
        for file in json.loads(answer)["Result"]["Files"] or []:
            assert not file.get("ChunkMatches")
            for match in file.get("LineMatches") or []:
                assert match["FileName"] is True
                assert base64.b64decode(match["Line"]).decode() == file["FileName"]
