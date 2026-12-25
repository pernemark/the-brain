"""Step 1 of a code search asks each group for its share first, and once more only where that could
change what is taken (M08-29). The numbers in the docstrings are the acceptance criteria of
``docs/work/M08-29.md``. A scripted Zoekt, and the real one for criterion 2; a test of criterion 4
uses real PostgreSQL and OpenSearch too. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections import Counter
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.config import Settings
from brain.search import zoekt_answer_calc as answers
from brain.search import zoekt_client
from brain.search import zoekt_query_policy as query
from brain.search.search_errors import CodeIndexUnavailable
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_bulk import shard
from tests.search.code_support import CodeWorld
from tests.search.combined_support import Both
from tests.search.failing_zoekt import UNAVAILABLE, Fails, Part
from tests.search.support import World, lines
from tests.search.test_code_index_groups import named
from tests.search.test_code_search_sets import Zoekt

pytestmark = pytest.mark.anyio

SOURCE = UUID(int=29)
# A file of the current snapshot and one of another, as the scripted answers list them.
NOW, OLD = False, True


def repositories(count: int) -> dict[str, str]:
    """``count`` repositories by name, each with its own snapshot, in the order of their names."""
    made = sorted(c.repository_name(SOURCE, repo) for repo in range(1, count + 1))
    return {name: f"{index:064x}" for index, name in enumerate(made, 1)}


class Listed:
    """What Zoekt has for each group of one repository: its files in order, each of the current
    snapshot or of another. A shorter answer is the beginning of a longer one. ``asked`` holds the
    group and the number of each request, ``queries`` its text."""

    def __init__(self, asked: dict[str, str], files: list[list[bool]]) -> None:
        self.names, self.versions, self.files = list(asked), asked, files
        self.asked: list[tuple[int, int]] = []
        self.queries: list[str] = []

    def answer(self, body: dict[str, Any]) -> dict[str, Any]:
        (name,) = named(body["Q"])
        group = self.names.index(name)
        count = body["Opts"]["MaxDocDisplayCount"]
        self.asked.append((group, count))
        self.queries.append(body["Q"])
        found = [
            {
                "Repository": name,
                "Version": "0" * 64 if old else self.versions[name],
                "FileName": f"{group}-{place}",
            }
            for place, old in enumerate(self.files[group][:count])
        ]
        return {"Result": {"Files": found}}

    def current(self, budget: int) -> list[list[answers.FileMatch]]:
        """What answers of ``budget`` files hold of the current snapshots."""
        return [
            [
                answers.FileMatch(name, self.versions[name], f"{group}-{place}")
                for place, old in enumerate(self.files[group][:budget])
                if not old
            ]
            for group, name in enumerate(self.names)
        ]


def settings() -> Settings:
    return Settings(zoekt_url="http://127.0.0.1:1")


async def candidates(listed: Listed) -> list[answers.FileMatch]:
    """By the client, without HTTP, so that hundreds of cases are quick."""
    client = zoekt_client.ZoektClient(settings())

    async def call(path: str, body: dict[str, Any], deadline: float | None = None) -> object:
        assert path == "/api/search"
        return listed.answer(body)

    client._call = call  # type: ignore[method-assign]
    try:
        return await client.candidates("needle", listed.versions)
    finally:
        await client.aclose()


# --- criterion 1: the same candidates ------------------------------------------------------------


def made(rng: random.Random, budget: int, groups: int, bound: int) -> list[list[bool]]:
    """The files of each group: empty, short, at the share, one more or full; and of another
    snapshot nowhere, within the first answer, beyond it, or both."""
    share = min(budget, 3 * -(-bound // groups))
    sizes = [0, rng.randrange(share + 1), share, share + 1, budget + 2]
    # One case in three has a few full groups among empty ones, which are then asked again.
    weights = [rng.random() ** 2 for _ in sizes]
    if rng.random() < 0.33:
        weights = [1.0, 0.0, 0.0, 0.03, 0.03]
    where = rng.choice(["nowhere", "nowhere", "first", "second", "both"])
    often = rng.choice([0.02, 0.2, 0.9])
    files = []
    for _ in range(groups):
        (size,) = rng.choices(sizes, weights)
        files.append(
            [
                OLD
                if (where in ("first", "both") and place < share and rng.random() < often)
                or (where in ("second", "both") and place >= share and rng.random() < often)
                else NOW
                for place in range(size)
            ]
        )
    return files


def check(listed: Listed, result: list[answers.FileMatch], budget: int, bound: int) -> str:
    """Against the answers of ``budget``. ``exact``, or ``short`` where the second answer alone
    had files of another snapshot."""
    today = answers.by_place(listed.current(budget), bound)
    assert len(set(result)) == len(result)
    assert all(listed.versions[one.repository] == one.version for one in result)
    lost, firsts = 0, {}
    for group, count in listed.asked:
        if group not in firsts:
            firsts[group] = count
        elif OLD not in listed.files[group][: firsts[group]]:
            lost += sum(listed.files[group][:count])
    assert max(Counter(group for group, _ in listed.asked).values()) <= 2
    if not lost:
        assert set(result) == set(today)
        return "exact"
    assert len(result) <= len(today)
    assert len(set(today) - set(result)) <= lost
    return "short"


@pytest.mark.parametrize(("seed", "cases", "budget"), [(1, 600, None), (2, 40, 500)])
async def test_the_candidates_are_those_of_answers_of_the_whole_budget(
    monkeypatch: pytest.MonkeyPatch, seed: int, cases: int, budget: int | None
) -> None:
    rng = random.Random(seed)
    seen: Counter[str] = Counter()
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 1)
    for _ in range(cases):
        most = budget or rng.randrange(1, 40)
        groups = rng.randrange(1, 81)
        per = rng.choice([500, rng.randrange(1, 81)])
        monkeypatch.setattr(zoekt_client, "CANDIDATE_BUDGET", most)
        monkeypatch.setattr(zoekt_client, "GROUP", per)
        bound = most * -(-groups // per)
        listed = Listed(repositories(groups), made(rng, most, groups, bound))
        result = await candidates(listed)
        seen[check(listed, result, most, bound)] += 1
        seen["twice" if len(listed.asked) > groups else "once"] += 1
    assert seen["twice"] >= cases / 5, seen
    assert seen["once"] >= cases / 5, seen
    assert min(seen["exact"], seen["short"]) > 0, seen


@pytest.mark.parametrize(
    ("bound", "groups", "margin", "share"),
    [(500, 3, 1, 167), (500, 3, 2, 334), (500, 2, 1, 250), (3000, 54, 3, 168), (500, 1, 1, 500)],
)
def test_a_share_that_does_not_divide_evenly_is_rounded_up(
    bound: int, groups: int, margin: int, share: int
) -> None:
    """Before the margin, so that the groups together can fill the bound."""
    assert answers.first_share(bound, groups, 500, margin) == share


# --- criterion 3: what is asked ------------------------------------------------------------------


def now(count: int) -> list[bool]:
    return [NOW] * count


def old(count: int) -> list[bool]:
    return [OLD] * count


# With a budget and a bound of 12 and four groups, the share is 9. By case: the files of each group,
# and what the second round asks of whom.
ROUNDS: dict[str, tuple[list[list[bool]], list[tuple[int, int]]]] = {
    "the others are empty": ([now(20), [], [], []], [(0, 12)]),
    "the bound less the others": ([now(20), now(2), [], []], [(0, 10)]),
    "one short of the bound": ([now(20), now(1), now(1), []], [(0, 10)]),
    "exactly the bound": ([now(20), now(1), now(1), now(1)], []),
    "every cut group fills its places": ([now(20)] * 4, []),
    "one cut group beside short ones": ([now(20), now(2), now(2), now(2)], []),
    "exactly the share": ([now(9), [], [], []], [(0, 12)]),
    "below the share": ([now(8), [], [], []], []),
    "old files do not count": ([now(20), old(3), [], []], [(0, 12)]),
    "old files beyond the rest": ([old(7) + now(13), now(20), now(1), []], [(0, 12)]),
    "old files within the places": ([[OLD, *now(19)], now(20), now(20), now(20)], []),
    "only old files": ([old(20), [], [], []], [(0, 12)]),
    "two of them": ([now(10), now(1), now(1), old(9)], [(0, 10), (3, 12)]),
}


@pytest.mark.parametrize("case", ROUNDS)
async def test_the_second_round(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    files, again = ROUNDS[case]
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 1)
    monkeypatch.setattr(zoekt_client, "CANDIDATE_BUDGET", 12)
    listed = Listed(repositories(4), files)
    tapped = q.Tapped(lambda r: httpx.Response(200, json=listed.answer(json.loads(r.content))))
    client = zoekt_client.ZoektClient(settings(), tapped)
    await client.candidates("needle", listed.versions)
    await client.aclose()
    assert listed.asked == [(group, 9) for group in range(4)] + again
    # The same repositories at the same snapshots, and no list in between.
    assert [done.path for done in tapped.exchanges] == ["/api/search"] * len(listed.asked)
    for (group, _), text in zip(listed.asked, listed.queries, strict=True):
        assert text == listed.queries[group]


async def test_one_group_is_asked_once_for_the_whole_budget() -> None:
    listed = Listed(repositories(1), [now(600)])
    found = await candidates(listed)
    assert listed.asked == [(0, 500)]
    assert len(found) == 500


@pytest.mark.parametrize(("count", "share"), [(100, 500), (200, 375), (3000, 150)])
async def test_the_first_request_asks_for_three_times_the_share(count: int, share: int) -> None:
    names = repositories(count)
    tapped = c.scripted()
    client = zoekt_client.ZoektClient(settings(), tapped)
    await client.candidates("needle", names)
    await client.aclose()
    assert {done.request["Opts"]["MaxDocDisplayCount"] for done in tapped.exchanges} == {share}


# --- criterion 4: time and failure ---------------------------------------------------------------

# Four groups of one repository, the first of which is asked twice.
TWICE = [now(20), [], [], []]


def small(monkeypatch: pytest.MonkeyPatch) -> Listed:
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 1)
    monkeypatch.setattr(zoekt_client, "CANDIDATE_BUDGET", 12)
    return Listed(repositories(4), TWICE)


@pytest.mark.parametrize("given", [False, True])
async def test_both_rounds_end_at_one_deadline_and_nothing_is_sent_after_it(
    monkeypatch: pytest.MonkeyPatch, given: bool
) -> None:
    listed = small(monkeypatch)
    loop = asyncio.get_running_loop()
    real, past = loop.time, [0.0]
    monkeypatch.setattr(loop, "time", lambda: real() + past[0])
    until = loop.time() + 10 if given else None
    later = [0.0]
    client = zoekt_client.ZoektClient(
        settings(),
        httpx.MockTransport(
            lambda request: httpx.Response(200, json=listed.answer(json.loads(request.content)))
        ),
    )
    inner = client._call
    deadlines: list[float | None] = []

    async def call(path: str, body: dict[str, Any], deadline: float | None = None) -> object:
        deadlines.append(deadline)
        try:
            return await inner(path, body, deadline)
        finally:
            if len(deadlines) == 4:
                past[0] = later[0]  # the clock jumps when the first round is over

    client._call = call  # type: ignore[method-assign]
    await client.candidates("needle", listed.versions, until)
    assert len(deadlines) == 5
    assert len(set(deadlines)) == 1
    assert until is None or deadlines[0] == until
    # The same, but the time is over before the second round: longer than the client's own.
    listed.asked.clear()
    deadlines.clear()
    later[0] = 100.0
    until = loop.time() + 10 if given else None
    with pytest.raises(CodeIndexUnavailable):
        await client.candidates("needle", listed.versions, until)
    assert listed.asked == [(group, 9) for group in range(4)]
    await client.aclose()


@pytest.mark.parametrize("name", UNAVAILABLE)
async def test_a_failure_of_the_second_round_fails_the_search(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    listed = small(monkeypatch)
    loop = asyncio.get_running_loop()
    real, past = loop.time, [0.0]
    monkeypatch.setattr(loop, "time", lambda: real() + past[0])
    failure = UNAVAILABLE[name]

    async def fail(part: Part) -> httpx.Response:
        if name == "never":
            past[0] = 100.0  # the deadline passes while Zoekt is silent
        return await failure(part)

    good = httpx.MockTransport(
        lambda request: httpx.Response(200, json=listed.answer(json.loads(request.content)))
    )
    client = zoekt_client.ZoektClient(settings(), Fails(good, "candidates", fail, nth=5))
    with pytest.raises(CodeIndexUnavailable):
        await client.candidates("needle", listed.versions)
    await client.aclose()
    assert listed.asked == [(group, 9) for group in range(4)]  # the fifth request failed


async def test_no_candidate_of_the_first_round_is_shown(
    world: World,
    code: CodeWorld,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The documents come, with the warning of M08-23 (criterion 4)."""
    code.connect = world.connect
    both = Both(world, code)
    pages, repo = await world.source(), await code.source()
    page = await world.add(pages, "p.md", lines("needle"))
    files = {f"{n:02d}.py": f"needle {n}\n".encode() for n in range(20)}
    shards = [await both.files(repo, 1, files)]
    for number in (2, 3, 4):
        shards.append(await both.files(repo, number, {"a.py": b"other\n"}))
    await both.index(pages, repo)
    for source in (pages, repo):
        await world.execute(
            "INSERT INTO coverage_sources (source_id, partial, finished_at) "
            "VALUES (%s, false, now())",
            source,
        )
    zoekt = Zoekt(
        {one.name: (one.snapshot, list(files) if one is shards[0] else []) for one in shards}
    )
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 1)
    monkeypatch.setattr(zoekt_client, "CANDIDATE_BUDGET", 12)
    whole = await both.search("needle", pages, repo, code=zoekt.tapped, limit=3)
    assert len(zoekt.tapped.of("/api/list")) == 1
    asked = [
        done.request["Opts"]["MaxDocDisplayCount"]
        for done in zoekt.tapped.of("/api/search")
        if not done.request["Opts"].get("ChunkMatches")
    ]
    assert asked == [9, 9, 9, 9, 12]
    assert not whole.partial
    caplog.clear()
    fails = Fails(zoekt.tapped, "candidates", UNAVAILABLE["503"], nth=5)
    found = await both.search("needle", pages, repo, code=fails)
    assert [hit.facts.asset.id for hit in found.hits] == [page]
    assert (found.partial, found.more) == (True, False)
    assert fails.asked == ["list", *["candidates"] * 5]
    warnings = [
        record.__dict__.get("fields")
        for record in caplog.records
        if record.name.startswith("brain") and record.levelno >= logging.WARNING
    ]
    assert warnings == [{"error": CodeIndexUnavailable.__name__}]


# --- criterion 2: the real Zoekt -----------------------------------------------------------------

# By word, the files of each of eight repositories that hold it. In groups of two and with a bound
# of 12, the share of a group is 9.
WORDS = {
    "everywhere": dict.fromkeys(range(1, 9), 5),  # every group cut, none asked again
    "somewhere": {1: 10, 2: 10, 6: 1},  # more files than the bound, in some
    "singular": {5: 20},  # in one, more than the bound
    "seldom": {1: 2, 3: 1, 7: 2},  # fewer than the bound
    "nowhere": {},
    "alone": {4: 10},  # in one, more than the share and fewer than the bound
}


async def every(code: CodeWorld, text: str, part: dict[str, str], count: int) -> set[str]:
    """The files that one request for ``part`` finds, asked for ``count``."""
    body = {"Q": query.names_query(text, part), "Opts": zoekt_client._options(count)}
    async with httpx.AsyncClient(base_url=code.zoekt_url, trust_env=False) as client:
        answer = (await client.post("/api/search", json=body)).raise_for_status().content
    return {
        f"{one.repository}/{one.name}" for one in answers.file_matches(json.loads(answer), count)
    }


async def test_each_group_gives_as_many_as_it_did(
    zoekt: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await zoekt.source()
    held = {}
    for repo in range(1, 9):
        files = {
            f"{word}-{n:02d}.txt": f"holds {word} {n}\n".encode()
            for word, counts in WORDS.items()
            for n in range(counts.get(repo, 0))
        } or {"empty.txt": b"nothing here\n"}
        held[repo] = await shard(zoekt, source, repo, files, set(files))
    await zoekt.until(source, {f"r{repo}": one.snapshot for repo, one in held.items()})
    asked = {one.name: one.snapshot for one in held.values()}
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 2)
    monkeypatch.setattr(zoekt_client, "CANDIDATE_BUDGET", 12)
    ordered = sorted(asked)
    parts = [{name: asked[name] for name in ordered[n : n + 2]} for n in range(0, 8, 2)]
    for word in WORDS:
        matching = [await every(zoekt, word, part, 500) for part in parts]
        assert sum(map(len, matching)) == sum(WORDS[word].values()), word
        before = [await every(zoekt, word, part, 12) for part in parts]
        today = answers.by_place(
            [
                [answers.FileMatch(one.split("/", 1)[0], "", one) for one in sorted(found)]
                for found in before
            ],
            12,
        )
        client = zoekt_client.ZoektClient(zoekt.settings())
        result = await client.candidates(word, asked)
        await client.aclose()
        taken = [f"{one.repository}/{one.name}" for one in result]
        assert len(set(taken)) == len(taken), word
        assert len(taken) == len(today), word
        for part, found in zip(parts, matching, strict=True):
            of_part = {one for one in taken if one.split("/", 1)[0] in part}
            assert len(of_part) == sum(one.repository in part for one in today), word
            assert of_part <= found, word
            if len(of_part) == len(found):
                assert of_part == found, word
