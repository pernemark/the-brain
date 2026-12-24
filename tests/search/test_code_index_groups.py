"""Every request to Zoekt names a bounded group of repositories, and the job reads Zoekt's counts
strictly (M08-14 criteria 4, 5 and 8). A scripted Zoekt; real PostgreSQL and Git mirrors;
synthetic data only."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.config import Settings
from brain.search import zoekt_client
from brain.search.search_errors import CodeIndexRejected, CodeIndexUnavailable
from tests.permissions.leak.harness import serialise
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.code_support import CodeWorld

pytestmark = pytest.mark.anyio

REPOSITORIES = 5
_NAME = re.compile(r"brain-[0-9a-f-]{36}-r[0-9]+(?![0-9a-z\[])")


def named(query: str) -> list[str]:
    """The repositories a query names, each once."""
    return sorted(set(_NAME.findall(query)))


def kind(query: str) -> str:
    if query.startswith("r:^(") and "$ (type:filename " in query:
        return "names"
    if query.startswith("brain") or " -r:" in query or "r[0-9]+" in query:
        return "unknown"
    if "branch:" in query:
        return "at" if query.startswith("r:") else "lines"
    return "list"


class Zoekt:
    """Lists and finds what ``snapshots`` says, only for the repositories a request names, and
    adds to every answer one repository that was not asked, at its own snapshot."""

    def __init__(self, snapshots: dict[str, str], unknown: dict[str, str] | None = None) -> None:
        self.snapshots = snapshots
        self.unknown = unknown or {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        query = json.loads(request.content)["Q"]
        names = named(query)
        unasked = [name for name in self.snapshots if name not in names]
        extra = {unasked[0]: self.snapshots[unasked[0]]} if unasked else {}
        if request.url.path == "/api/list":
            if kind(query) == "unknown":
                held = {**self.unknown, **{name: self.snapshots[name] for name in names[:1]}}
                return httpx.Response(200, json=c.listing(held, 1))
            answer = c.listing({name: self.snapshots[name] for name in names}, 1)
            answer["List"]["Repos"] += c.listing(extra, 99)["List"]["Repos"]
            return httpx.Response(200, json=answer)
        files = [c.file_match(name, self.snapshots[name], "a.txt") for name in names]
        files += [c.file_match(name, version, "a.txt") for name, version in extra.items()]
        return httpx.Response(200, json=c.answer(*files))


async def five(code: CodeWorld) -> tuple[UUID, dict[str, str]]:
    """A source of five indexed repositories of one file each; their names and snapshots."""
    source = await code.source()
    for repo in range(1, REPOSITORIES + 1):
        await code.repository(source, repo, {b"a.txt": b"needle %d\n" % repo}, full=f"a/r{repo}")
    await code.run(source, c.scripted())
    for name in code.spool.iterdir():
        name.unlink()
    snapshots = {
        c.repository_name(source, repo): await code.newest(source, repo) or ""
        for repo in range(1, REPOSITORIES + 1)
    }
    return source, snapshots


def requests(tapped: q.Tapped) -> dict[str, list[list[str]]]:
    found: dict[str, list[list[str]]] = {}
    for done in tapped.exchanges:
        query = done.request["Q"]
        found.setdefault(kind(query), []).append(named(query))
    return found


async def test_no_request_of_the_job_or_a_search_names_more_than_a_group(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, snapshots = await five(code)
    beside, hidden = await five(code)  # another source, outside the search
    assert beside != source
    everything = sorted(snapshots)
    alone = await code.find("needle", source, transport=q.Tapped(Zoekt(snapshots).handle))
    assert len(alone.hits) == REPOSITORIES
    monkeypatch.setattr(zoekt_client, "GROUP", 2)
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 2)

    unknown = {c.repository_name(source, 99): "0" * 64}
    job = q.Tapped(Zoekt(snapshots, unknown).handle)
    await code.run(source, job)
    asked = requests(job)
    assert set(asked) == {"list", "at", "unknown"}
    for one in ("list", "at"):
        assert [len(group) for group in asked[one]] == [2, 2, 1]
        assert sorted(name for group in asked[one] for name in group) == everything
    assert asked["unknown"] == [everything]
    # The counts of repositories that were not asked (99) did not make any of them incomplete.
    assert code.requests(source) == ["r99.delete"]

    search = q.Tapped(Zoekt({**snapshots, **hidden}).handle)
    found = await code.find("needle", source, transport=search)
    assert serialise(found) == serialise(alone)
    asked = requests(search)
    for one in ("list", "names"):
        assert [len(group) for group in asked[one]] == [2, 2, 1]
        assert sorted(name for group in asked[one] for name in group) == everything
    assert all(len(group) == 1 for group in asked["lines"])
    sent = "".join(done.request["Q"] for done in search.exchanges)
    assert not any(name in sent for name in hidden)


async def test_step_one_drops_what_its_request_did_not_ask_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A repository of another group, at the snapshot that its own request names, and one of the
    group at the snapshot of its neighbour."""
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 2)
    names = [c.repository_name(UUID(int=1), repo) for repo in range(1, 5)]
    snapshots = {name: f"{number:064x}" for number, name in enumerate(names)}
    zoekt = Zoekt(snapshots)

    def handle(request: httpx.Request) -> httpx.Response:
        response = zoekt.handle(request)
        if request.url.path == "/api/list":
            return response
        first, second = named(json.loads(request.content)["Q"])
        answer = json.loads(response.content)
        answer["Result"]["Files"].append(c.file_match(first, snapshots[second], "a.txt"))
        return httpx.Response(200, json=answer)

    client = zoekt_client.ZoektClient(Settings(zoekt_url="http://127.0.0.1:1"), q.Tapped(handle))
    matches = await client.candidates("needle", snapshots)
    assert {match.repository: match.version for match in matches} == snapshots
    assert len(matches) == len(names)
    assert sorted(await client.served(names)) == names
    await client.aclose()


BAD_COUNTS: dict[str, Any] = {
    "missing": None,
    "negative": -1,
    "bool": True,
    "float": 1.0,
    "string": "LEAK-CANARY-7",
}


def with_count(count: Any, query_kind: str) -> Callable[[dict[str, str]], q.Tapped]:
    def make(snapshots: dict[str, str]) -> q.Tapped:
        zoekt = Zoekt(snapshots)

        def handle(request: httpx.Request) -> httpx.Response:
            response = zoekt.handle(request)
            query = json.loads(request.content)["Q"]
            if request.url.path != "/api/list" or kind(query) != query_kind:
                return response
            answer = json.loads(response.content)
            for entry in answer["List"]["Repos"]:
                if count is None:
                    del entry["Stats"]["Documents"]
                else:
                    entry["Stats"]["Documents"] = count
            return httpx.Response(200, json=answer)

        return q.Tapped(handle)

    return make


@pytest.mark.parametrize("query_kind", ["list", "at"])
@pytest.mark.parametrize("case", BAD_COUNTS)
async def test_a_bad_count_fails_the_job_and_nothing_of_it_is_shown(
    code: CodeWorld, case: str, query_kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    source, snapshots = await five(code)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(CodeIndexRejected) as caught:
        await code.run(source, with_count(BAD_COUNTS[case], query_kind)(snapshots))
    assert str(caught.value) == CodeIndexRejected.text
    assert caught.value.__context__ is None
    assert "LEAK-CANARY" not in repr(caught.value) + caplog.text
    assert code.requests(source) == []


async def test_a_search_reads_no_count(code: CodeWorld) -> None:
    source, snapshots = await five(code)
    answers = []
    for count in (1, 0, 99, None, -1, "LEAK-CANARY-7"):
        found = await code.find("needle", source, transport=with_count(count, "list")(snapshots))
        answers.append(serialise(found))
    assert len(set(answers)) == 1
    assert "LEAK-CANARY" not in answers[0]


CUT = ("Crashes", "FilesSkipped", "ShardsSkipped")
FAILURES: dict[str, type[Exception]] = {
    "fails": CodeIndexUnavailable,
    **dict.fromkeys(CUT, CodeIndexUnavailable),
}


def second_fails(snapshots: dict[str, str], query_kind: str, how: str) -> q.Tapped:
    """A Zoekt whose second request of ``query_kind`` fails or is cut."""
    zoekt, seen = Zoekt(snapshots), []

    def handle(request: httpx.Request) -> httpx.Response:
        response = zoekt.handle(request)
        query = json.loads(request.content)["Q"]
        if kind(query) != query_kind:
            return response
        seen.append(query)
        if len(seen) != 2:
            return response
        if how == "fails":
            return httpx.Response(500, content=b"LEAK-CANARY-8")
        answer = json.loads(response.content)
        part = answer["Result" if "Result" in answer else "List"]
        part[how] = 1
        return httpx.Response(200, json=answer)

    return q.Tapped(handle)


@pytest.mark.parametrize("query_kind", ["list", "names"])
@pytest.mark.parametrize("how", FAILURES)
async def test_a_failing_group_fails_the_whole_search(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, how: str, query_kind: str
) -> None:
    source, snapshots = await five(code)
    monkeypatch.setattr(zoekt_client, "GROUP", 2)
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 2)
    with pytest.raises(FAILURES[how]) as caught:
        await code.find("needle", source, transport=second_fails(snapshots, query_kind, how))
    assert str(caught.value) == FAILURES[how].text  # type: ignore[attr-defined]
    assert caught.value.__context__ is None


@pytest.mark.parametrize("query_kind", ["list", "at"])
@pytest.mark.parametrize("how", FAILURES)
async def test_a_failing_group_fails_the_job_before_anything_is_changed(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, how: str, query_kind: str
) -> None:
    source, snapshots = await five(code)
    monkeypatch.setattr(zoekt_client, "GROUP", 2)
    gone = c.repository_name(source, 1)
    del snapshots[gone]  # it would be spooled
    manifests = await code.rows("SELECT repo_key, created_at FROM code_index_snapshots ORDER BY 1")
    with pytest.raises(FAILURES[how]):
        await code.run(source, second_fails(snapshots | {gone: "0" * 64}, query_kind, how))
    assert code.requests(source) == []
    rows = await code.rows("SELECT repo_key, created_at FROM code_index_snapshots ORDER BY 1")
    assert rows == manifests


@pytest.mark.parametrize("query_kind", ["list", "names"])
async def test_the_requests_of_one_search_share_a_deadline(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch, query_kind: str
) -> None:
    """Each request is within the time of one; the two together are not."""
    source, snapshots = await five(code)
    monkeypatch.setattr(zoekt_client, "GROUP", 3)
    monkeypatch.setattr(zoekt_client, "NAMES_GROUP", 3)
    monkeypatch.setattr(zoekt_client, "QUERY_TIMEOUT", 1.0)
    monkeypatch.setattr(zoekt_client, "_TRANSFER_TIMEOUT", 0.0)
    zoekt = Zoekt(snapshots)

    async def slow(request: httpx.Request) -> httpx.Response:
        if kind(json.loads(request.content)["Q"]) == query_kind:
            await asyncio.sleep(0.6)
        return zoekt.handle(request)

    with pytest.raises(CodeIndexUnavailable):
        await code.find("needle", source, transport=httpx.MockTransport(slow))
