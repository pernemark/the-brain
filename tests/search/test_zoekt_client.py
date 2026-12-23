"""The Zoekt client, the reading of its answers and the settings (M08-5 criteria 9 and 11)."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError

from brain.config import Settings
from brain.search import zoekt_answer_calc as answers
from brain.search import zoekt_client
from brain.search import zoekt_query_policy as query
from brain.search.code_results import CodeLines
from brain.search.search_errors import CodeIndexRejected, CodeIndexUnavailable, SearchError
from brain.search.zoekt_client import ZoektClient
from tests.search import code_support as c
from tests.search import query_support as q

pytestmark = pytest.mark.anyio

SETTINGS = Settings(zoekt_url="http://127.0.0.1:1")
SOURCE = UUID(int=9)
NAME = c.repository_name(SOURCE, 1)
SNAPSHOT = "a" * 64
ASKED = {NAME: SNAPSHOT}
CANARY = "LEAK-CANARY-001"


# --- settings ------------------------------------------------------------------------------------


def test_the_settings_are_unset_by_default() -> None:
    settings = Settings()
    assert settings.zoekt_url is None
    assert settings.zoekt_spool_dir is None
    assert not ZoektClient(settings).configured


@pytest.mark.parametrize(
    "values",
    [
        {"zoekt_url": "http://user:s3cr3t-pw@127.0.0.1"},
        {"zoekt_url": "http://s3cr3t-pw@127.0.0.1"},
        {"zoekt_url": "http://127.0.0.1?s3cr3t-pw"},
        {"zoekt_url": "http://127.0.0.1#s3cr3t-pw"},
        {"zoekt_url": "ftp://127.0.0.1"},
        {"zoekt_url": "file:///data/index"},
        {"zoekt_url": ""},
        {"zoekt_spool_dir": "spool"},
        {"zoekt_spool_dir": "../spool"},
    ],
)
def test_refused_settings(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as caught:
        Settings(**values)
    assert "s3cr3t-pw" not in str(caught.value)


def test_accepted_settings() -> None:
    url = "https://zoekt.example.test:6070"
    settings = Settings(zoekt_url=url, zoekt_spool_dir=Path("/data/spool"))
    assert "zoekt.example" not in repr(settings)
    client = ZoektClient(settings)
    assert client.configured
    assert repr(client) == "<ZoektClient>"


# --- answers -------------------------------------------------------------------------------------


WANTED = answers.FileMatch(NAME, SNAPSHOT, "a")


def one(*chunks: Any) -> tuple[CodeLines, ...] | None:
    return answers.matching_lines(c.answer(c.file_match(NAME, SNAPSHOT, "a", *chunks)), WANTED)


def lines(*chunks: Any) -> list[tuple[int, int, str]]:
    found = one(*chunks)
    assert found is not None
    return [(line.start, line.end, line.text) for line in found]


def test_the_lines_of_a_file() -> None:
    assert lines(c.chunk(b"needle\r\n", 3), c.chunk(b"a\nneedle", 7, 2)) == [
        (3, 3, "needle\r"),
        (7, 8, "a\nneedle"),
    ]
    assert lines(c.chunk(b"\xff needle\n")) == [(1, 1, "\ufffd needle")]


def test_at_most_five_chunks() -> None:
    assert len(lines(*(c.chunk(b"needle\n", number) for number in range(1, 9)))) == 5


def test_a_long_line_is_cut_around_its_match() -> None:
    text = "å" * 3000 + "needle" + "z" * 3000
    ((start, end, cut),) = lines(c.chunk(text.encode(), 4, 6000))
    assert (start, end, len(cut)) == (4, 4, answers.MAX_SNIPPET_CHARS)
    assert "needle" in cut
    assert cut in text
    ((start, end, cut),) = lines(c.chunk(b"a\n" * 1500 + b"needle\n", 1, 3000))
    assert cut.endswith("needle")
    assert end == 1501
    assert end - start == cut.count("\n")


def test_a_match_in_the_path_has_no_lines() -> None:
    assert lines(c.chunk(b"src/needle.txt", by_name=True)) == []


def test_the_text_zoekt_keeps_for_an_unindexed_file_is_no_match() -> None:
    held = b"NOT-INDEXED: contains binary content"
    assert one(c.chunk(held)) is None
    assert lines(c.chunk(held), c.chunk(b"a", by_name=True)) == []


def test_no_repr_shows_what_was_found() -> None:
    found = one(c.chunk(CANARY.encode()))
    assert found is not None
    file = answers.FileMatch(CANARY, CANARY, CANARY)
    assert CANARY not in repr(found) + repr(file)


def test_the_lines_are_those_of_the_wanted_file_and_version() -> None:
    others = [
        c.file_match(NAME, "b" * 64, "a"),
        c.file_match(NAME, SNAPSHOT, "A"),
        c.file_match(NAME + "2", SNAPSHOT, "a"),
    ]
    assert answers.matching_lines(c.answer(*others), WANTED) is None
    mine = c.file_match(NAME, SNAPSHOT, "a", c.chunk(b"mine\n"))
    found = answers.matching_lines(c.answer(*others, mine), WANTED)
    assert found is not None
    assert [line.text for line in found] == ["mine"]


def test_the_budget_bounds_the_candidates() -> None:
    files = [c.file_match(NAME, SNAPSHOT, str(number)) for number in range(5)]
    assert [match.name for match in answers.file_matches(c.answer(*files), 2)] == ["0", "1"]


def test_a_repository_in_two_shards_has_both_versions() -> None:
    entry = c.listing({NAME: "a"})["List"]["Repos"] + c.listing({NAME: "b"})["List"]["Repos"]
    assert answers.versions({"List": {"Repos": entry}}) == {NAME: {"a", "b"}}
    assert answers.versions({"List": {"Repos": None}}) == {}


def _set(*path: Any, value: Any) -> Callable[[dict[str, Any]], Any]:
    def change(found: dict[str, Any]) -> Any:
        place: Any = found
        for key in path[:-1]:
            place = place[key]
        place[path[-1]] = value
        return found

    return change


FILE = ("Result", "Files", 0)
CHUNK = (*FILE, "ChunkMatches", 0)
BROKEN: dict[str, Callable[[dict[str, Any]], Any]] = {
    "not an object": lambda _: [],
    "null": lambda _: None,
    "no result": lambda _: {},
    "result list": _set("Result", value=[]),
    "files object": _set("Result", "Files", value={}),
    "file string": _set(*FILE, value=CANARY),
    "name number": _set(*FILE, "FileName", value=1),
    "repository missing": _set(*FILE, "Repository", value=None),
    "version number": _set(*FILE, "Version", value=1),
    "chunks object": _set(*FILE, "ChunkMatches", value={"a": 1}),
    "chunk string": _set(*CHUNK, value="x"),
    "content not base64": _set(*CHUNK, "Content", value=CANARY + "!"),
    "content list": _set(*CHUNK, "Content", value=[]),
    "by name not a bool": _set(*CHUNK, "FileName", value=0),
    "line zero": _set(*CHUNK, "ContentStart", "LineNumber", value=0),
    "line bool": _set(*CHUNK, "ContentStart", "LineNumber", value=True),
    "line float": _set(*CHUNK, "ContentStart", "LineNumber", value=1.0),
    "line too large": _set(*CHUNK, "ContentStart", "LineNumber", value=10**8),
    "offset negative": _set(*CHUNK, "ContentStart", "ByteOffset", value=-1),
    "no place": _set(*CHUNK, "ContentStart", value=None),
    "match before the chunk": _set(*CHUNK, "Ranges", 0, "Start", "ByteOffset", value=1),
    "match after the chunk": _set(*CHUNK, "Ranges", 0, "Start", "ByteOffset", value=999),
}
CONTENT = list(BROKEN)[list(BROKEN).index("chunks object") :]


@pytest.mark.parametrize("case", BROKEN)
def test_another_form_is_refused_as_a_whole(case: str) -> None:
    whole = c.answer(c.file_match(NAME, SNAPSHOT, CANARY), c.file_match(NAME, SNAPSHOT, "b"))
    broken = BROKEN[case](copy.deepcopy(whole))
    with pytest.raises(CodeIndexRejected) as caught:
        answers.matching_lines(broken, answers.FileMatch(NAME, SNAPSHOT, CANARY))
    assert str(caught.value) == CodeIndexRejected.text
    assert caught.value.__context__ is None
    if case in CONTENT:  # the reading of the candidates does not look at it
        assert len(answers.file_matches(broken, 10)) == 2
    else:
        with pytest.raises(CodeIndexRejected):
            answers.file_matches(broken, 10)


# --- requests ------------------------------------------------------------------------------------


async def search(transport: httpx.AsyncBaseTransport) -> list[answers.FileMatch]:
    client = ZoektClient(SETTINGS, transport)
    try:
        return await client.candidates("needle", ASKED)
    finally:
        await client.aclose()


# Fixed, so that Zoekt derives none from the size of the corpus.
LIMITS = {
    "MaxWallTime": 10_000_000_000,
    "ShardMaxMatchCount": 10_000_000,
    "TotalMaxMatchCount": 10_000_000,
}


async def test_the_request() -> None:
    tapped = c.scripted(c.answer(c.file_match(NAME, SNAPSHOT, "a")))
    assert [match.name for match in await search(tapped)] == ["a"]
    (sent,) = tapped.exchanges
    assert (sent.method, sent.path) == ("POST", "/api/search")
    assert sent.request == {
        "Q": query.names_query("needle", ASKED),
        "Opts": {"MaxDocDisplayCount": 500, **LIMITS},
    }


async def test_the_request_for_lines() -> None:
    tapped = c.scripted(c.answer(c.file_match(NAME, SNAPSHOT, "a")))
    client = ZoektClient(SETTINGS, tapped)
    found = await client.lines("needle", WANTED, client.deadline())
    await client.aclose()
    assert found is not None
    assert [line.text for line in found] == ["needle"]
    (sent,) = tapped.exchanges
    assert sent.request == {
        "Q": query.lines_query("needle", NAME, SNAPSHOT, "a"),
        "Opts": {
            "MaxDocDisplayCount": 1,
            "ChunkMatches": True,
            "MaxMatchDisplayCount": 1000,
            **LIMITS,
        },
    }


async def test_the_lists_name_the_repositories_they_are_about() -> None:
    other = c.repository_name(UUID(int=8), 1)
    second = c.repository_name(SOURCE, 2)
    listed = {NAME: SNAPSHOT, second: SNAPSHOT, other: SNAPSHOT, "github.com/x/y": "HEAD"}
    tapped = c.scripted(listed=listed)
    client = ZoektClient(SETTINGS, tapped)
    assert await client.served([NAME]) == {NAME: {SNAPSHOT}}
    held = await client.shards([NAME])
    assert [(one.versions, one.documents) for one in held.values()] == [(frozenset({SNAPSHOT}), 2)]
    assert "documents" not in repr(held[NAME])
    assert await client.documents_at(ASKED) == {NAME: 2}
    assert await client.unknown(SOURCE, {NAME}) == {"r2"}
    assert await client.unknown(SOURCE, set()) == {"r1", "r2"}
    await client.aclose()
    restriction = f"r:^brain-({SOURCE})-r[0-9]+$"
    assert [done.request for done in tapped.exchanges] == [
        {"Q": f"r:^({NAME})$"},
        {"Q": f"r:^({NAME})$"},
        {"Q": f"r:^({NAME})$ ((r:^({NAME})$ branch:{SNAPSHOT}))"},
        {"Q": f"{restriction} -r:^({NAME})$"},
        {"Q": restriction},
    ]


async def test_an_unset_url_makes_no_request() -> None:
    client = ZoektClient(Settings())
    with pytest.raises(CodeIndexUnavailable):
        await client.candidates("needle", ASKED)
    await client.aclose()


def raising(error: Exception) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        raise error

    return httpx.MockTransport(handle)


def answering(status: int, content: bytes, **headers: str) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _: httpx.Response(status, content=content, headers=headers))


GOOD = json.dumps(c.answer(c.file_match(NAME, SNAPSHOT, CANARY))).encode()
FAILURES: dict[str, tuple[httpx.MockTransport, type[SearchError]]] = {
    "connect": (raising(httpx.ConnectError(CANARY)), CodeIndexUnavailable),
    "time-out": (raising(httpx.ReadTimeout(CANARY)), CodeIndexUnavailable),
    "500": (answering(500, GOOD), CodeIndexUnavailable),
    "418": (answering(418, GOOD), CodeIndexRejected),
    "400": (answering(400, b'{"Error":"' + CANARY.encode() + b'"}'), CodeIndexRejected),
    "redirect": (answering(302, GOOD, Location="http://127.0.0.1:2/"), CodeIndexRejected),
    "malformed": (answering(200, GOOD[:-1]), CodeIndexRejected),
    "not UTF-8": (answering(200, b'"\xff' + CANARY.encode()), CodeIndexRejected),
    "nested": (answering(200, b"[" * 100_000 + CANARY.encode()), CodeIndexRejected),
    "nested object": (answering(200, b'{"a":' * 100_000), CodeIndexRejected),
}


@pytest.mark.parametrize("case", FAILURES)
async def test_each_failure_is_one_fixed_error(case: str) -> None:
    transport, expected = FAILURES[case]
    with pytest.raises(expected) as caught:
        await search(transport)
    assert str(caught.value) == expected.text
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


@pytest.mark.parametrize("counter", ["Crashes", "FilesSkipped", "ShardsSkipped"])
async def test_an_answer_that_was_cut_short_is_an_error(counter: str) -> None:
    def zoekt(part: dict[str, Any], value: Any) -> ZoektClient:
        whole = {name: {**held, counter: value} for name, held in part.items()}
        return ZoektClient(SETTINGS, q.Tapped(lambda _: httpx.Response(200, json=whole)))

    found, listed = c.answer(c.file_match(NAME, SNAPSHOT, "a")), c.listing({NAME: SNAPSHOT})
    calls: list[tuple[dict[str, Any], Callable[[ZoektClient], Any]]] = [
        (found, lambda client: client.candidates("needle", ASKED)),
        (found, lambda client: client.lines("needle", WANTED, client.deadline())),
        (listed, lambda client: client.served([NAME])),
        (listed, lambda client: client.shards([NAME])),
        (listed, lambda client: client.documents_at(ASKED)),
        (listed, lambda client: client.unknown(SOURCE, [])),
    ]
    cases = [(1, CodeIndexUnavailable), ("0", CodeIndexRejected), (True, CodeIndexRejected)]
    for part, call in calls:
        assert await call(zoekt(part, 0))
        for value, expected in cases:
            with pytest.raises(expected) as caught:
                await call(zoekt(part, value))
            assert str(caught.value) == expected.text
            assert caught.value.__context__ is None


async def test_a_shard_with_another_branch_is_not_served() -> None:
    before = c.listing({NAME: SNAPSHOT})
    before["List"]["Repos"][0]["Repository"]["Branches"][0]["Name"] = "brain"
    client = ZoektClient(SETTINGS, q.Tapped(lambda _: httpx.Response(200, json=before)))
    assert await client.served([NAME]) == {NAME: frozenset()}


async def test_an_oversized_answer_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zoekt_client, "MAX_RESPONSE_BYTES", len(GOOD))
    assert await search(answering(200, GOOD))
    monkeypatch.setattr(zoekt_client, "MAX_RESPONSE_BYTES", len(GOOD) - 1)
    with pytest.raises(CodeIndexRejected):
        await search(answering(200, GOOD))


async def test_a_slow_answer_ends_in_time(monkeypatch: pytest.MonkeyPatch) -> None:
    async def drip() -> AsyncIterator[bytes]:
        while True:
            yield b" "
            await asyncio.sleep(0.01)

    monkeypatch.setattr(zoekt_client, "QUERY_TIMEOUT", 0.1)
    monkeypatch.setattr(zoekt_client, "_TRANSFER_TIMEOUT", 0.1)
    async with asyncio.timeout(5):
        with pytest.raises(CodeIndexUnavailable):
            await search(httpx.MockTransport(lambda _: httpx.Response(200, content=drip())))


def test_the_recorded_form_is_base64() -> None:
    assert base64.b64decode(c.chunk(b"needle\n")["Content"]) == b"needle\n"
