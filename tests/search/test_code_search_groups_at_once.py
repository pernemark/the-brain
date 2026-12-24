"""Step 1 asks about several groups at once, and fails closed (M08-20 criteria 2, 3 and 4). A
scripted Zoekt whose answers wait; synthetic data only."""

from __future__ import annotations

import asyncio
import json
import logging
from uuid import UUID

import httpx
import pytest

from brain.config import Settings
from brain.search import zoekt_client
from brain.search import zoekt_query_policy as query
from brain.search.search_errors import CodeIndexRejected, CodeIndexUnavailable
from tests.permissions.leak.harness import serialise
from tests.search import code_support as c
from tests.search.code_support import CodeWorld
from tests.search.test_code_index_groups import five, named

pytestmark = pytest.mark.anyio

SEVEN = 7
SNAPSHOT = "a" * 64
NAMES = [c.repository_name(UUID(int=1), repo) for repo in range(10, 10 + SEVEN)]
ASKED = dict.fromkeys(NAMES, SNAPSHOT)
CANARY = "LEAK-CANARY-9"
CUT = ("Crashes", "FilesSkipped", "ShardsSkipped")


class Gated:
    """A Zoekt that answers the request for a group (one repository each) when the test lets it,
    or in the way ``ends`` gives for it."""

    def __init__(self, ends: dict[int, str] | None = None) -> None:
        self.ends = ends or {}
        self.release = [asyncio.Event() for _ in NAMES]
        self.asked: list[int] = []
        self.open: set[int] = set()
        self.cancelled: set[int] = set()
        self.peak = 0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        (name,) = named(json.loads(request.content)["Q"])
        group = NAMES.index(name)
        self.asked.append(group)
        self.open.add(group)
        self.peak = max(self.peak, len(self.open))
        try:
            await self.release[group].wait()
        except asyncio.CancelledError:
            self.cancelled.add(group)
            raise
        finally:
            self.open.discard(group)
        how = self.ends.get(group, "answers")
        if how in ("unavailable", "rejected"):
            status = 500 if how == "unavailable" else 400
            return httpx.Response(status, content=CANARY.encode())
        answer = c.answer(c.file_match(name, SNAPSHOT, f"{group}.txt"))
        if how in CUT:
            answer["Result"][how] = 1
            answer["Result"]["Files"][0]["FileName"] = CANARY
        return httpx.Response(200, json=answer)

    async def until_open(self, *groups: int) -> None:
        async with asyncio.timeout(5):
            while not set(groups) <= self.open:
                await asyncio.sleep(0)


def client_of(gated: Gated) -> zoekt_client.ZoektClient:
    settings = Settings(zoekt_url="http://127.0.0.1:1")
    return zoekt_client.ZoektClient(settings, httpx.MockTransport(gated.handle))


@pytest.fixture
def one_each(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(zoekt_client, "GROUP", 1)


def test_the_constant_is_from_two_to_four() -> None:
    assert 2 <= zoekt_client.GROUPS_AT_ONCE <= 4


async def test_no_more_than_the_constant_are_open_and_each_is_asked_once(one_each: None) -> None:
    gated = Gated()
    client = client_of(gated)
    search = asyncio.create_task(client.candidates("needle", ASKED))
    limit = zoekt_client.GROUPS_AT_ONCE
    for ended in range(SEVEN):
        await gated.until_open(*range(ended, min(ended + limit, SEVEN)))
        for _ in range(20):  # time for a request too many to show
            await asyncio.sleep(0)
        assert gated.open == set(range(ended, min(ended + limit, SEVEN)))
        gated.release[ended].set()
    assert [match.name for match in await search] == [f"{group}.txt" for group in range(SEVEN)]
    assert gated.asked == list(range(SEVEN))
    assert gated.peak == limit
    await client.aclose()


async def test_up_to_a_group_makes_the_one_request_of_before() -> None:
    names = [c.repository_name(UUID(int=2), repo) for repo in range(1, 501)]
    asked = dict.fromkeys(names, SNAPSHOT)
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["Q"])
        return httpx.Response(200, json=c.answer())

    client = zoekt_client.ZoektClient(
        Settings(zoekt_url="http://127.0.0.1:1"), httpx.MockTransport(handle)
    )
    assert await client.candidates("needle", asked) == []
    assert sent == [query.names_query("needle", asked)]
    assert await client.candidates("needle", {}) == []
    assert len(sent) == 1
    await client.aclose()


async def test_answers_in_reverse_order_give_the_same_candidates(
    one_each: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = []
    for at_once in (1, 4):
        monkeypatch.setattr(zoekt_client, "GROUPS_AT_ONCE", at_once)
        gated = Gated()
        client = client_of(gated)
        search = asyncio.create_task(client.candidates("needle", ASKED))
        while not search.done():
            await asyncio.sleep(0.01)
            if gated.open:  # the one asked last answers first
                gated.release[max(gated.open)].set()
        found.append([(match.repository, match.name) for match in await search])
        await client.aclose()
    assert found[0] == found[1] == [(name, f"{group}.txt") for group, name in enumerate(NAMES)]


async def test_answers_in_reverse_order_give_the_same_results(
    code: CodeWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, snapshots = await five(code)
    monkeypatch.setattr(zoekt_client, "GROUP", 1)
    order = sorted(snapshots)
    answered: list[str] = []

    async def reversed_order(request: httpx.Request) -> httpx.Response:
        text = json.loads(request.content)["Q"]
        if request.url.path == "/api/list":
            return httpx.Response(200, json=c.listing({n: snapshots[n] for n in named(text)}, 1))
        (name,) = named(text)
        if text.startswith("type:filename"):
            await asyncio.sleep(0.05 * (len(order) - order.index(name)))
            answered.append(name)
        return httpx.Response(200, json=c.answer(c.file_match(name, snapshots[name], "a.txt")))

    found = []
    for at_once in (1, 4):
        monkeypatch.setattr(zoekt_client, "GROUPS_AT_ONCE", at_once)
        transport = httpx.MockTransport(reversed_order)
        found.append(await code.find("needle", source, transport=transport))
    assert answered[len(order) :] != order
    assert len(found[0].hits) == len(order)
    assert serialise(found[0]) == serialise(found[1])


ERRORS: dict[str, type[Exception]] = {
    "unavailable": CodeIndexUnavailable,
    "rejected": CodeIndexRejected,
    **dict.fromkeys(CUT, CodeIndexUnavailable),
    "deadline": CodeIndexUnavailable,
}


def assert_nothing_of_an_answer(error: BaseException, logged: str) -> None:
    assert str(error) == type(error).text  # type: ignore[attr-defined]
    assert error.__context__ is None
    assert error.__cause__ is None
    assert CANARY not in repr(error) + logged


@pytest.mark.parametrize("at", [0, 3, SEVEN - 1], ids=["first", "middle", "last"])
@pytest.mark.parametrize("how", ERRORS)
async def test_a_group_that_fails_fails_the_search_and_leaves_nothing_running(
    one_each: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    at: int,
    how: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    if how == "deadline":
        monkeypatch.setattr(zoekt_client, "QUERY_TIMEOUT", 0.3)
        monkeypatch.setattr(zoekt_client, "_TRANSFER_TIMEOUT", 0.0)
    gated = Gated({at: how})
    other = at - 1 if at else 1
    for group in range(SEVEN):
        if group < at and group != other:
            gated.release[group].set()
    client = client_of(gated)
    before = asyncio.all_tasks()
    search = asyncio.create_task(client.candidates("needle", ASKED))
    await gated.until_open(at, other)
    if how != "deadline":
        gated.release[at].set()
    # Well before the deadline of 15 s: nobody waits for the group that does not answer.
    async with asyncio.timeout(5):
        with pytest.raises(ERRORS[how]) as caught:
            await search
    assert_nothing_of_an_answer(caught.value, caplog.text)
    assert gated.open == set()
    assert other in gated.cancelled
    assert asyncio.all_tasks() == before
    await client.aclose()


async def test_of_two_groups_that_end_differently_the_first_to_end_gives_the_error(
    one_each: None, caplog: pytest.LogCaptureFixture
) -> None:
    gated = Gated({0: "unavailable", 1: "rejected"})
    client = client_of(gated)
    search = asyncio.create_task(client.candidates("needle", ASKED))
    await gated.until_open(0, 1)
    gated.release[1].set()
    async with asyncio.timeout(5):
        with pytest.raises(CodeIndexRejected) as caught:
            await search
    assert_nothing_of_an_answer(caught.value, caplog.text)
    assert gated.cancelled >= {0}
    assert gated.open == set()
    await client.aclose()


async def test_of_two_groups_that_have_ended_the_first_in_order_gives_the_error(
    one_each: None, caplog: pytest.LogCaptureFixture
) -> None:
    gated = Gated({0: "unavailable", 1: "rejected"})
    client = client_of(gated)
    search = asyncio.create_task(client.candidates("needle", ASKED))
    await gated.until_open(0, 1)
    gated.release[1].set()  # ends first, but both have ended when the search looks
    gated.release[0].set()
    with pytest.raises(CodeIndexUnavailable) as caught:
        await search
    assert_nothing_of_an_answer(caught.value, caplog.text)
    assert gated.open == set()
    await client.aclose()


async def test_the_groups_share_one_deadline(
    one_each: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each answer is within the time of one request; all of them are not."""
    monkeypatch.setattr(zoekt_client, "QUERY_TIMEOUT", 0.6)
    monkeypatch.setattr(zoekt_client, "_TRANSFER_TIMEOUT", 0.0)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.3)
        return httpx.Response(200, json=c.answer())

    settings = Settings(zoekt_url="http://127.0.0.1:1")
    client = zoekt_client.ZoektClient(settings, httpx.MockTransport(slow))
    with pytest.raises(CodeIndexUnavailable):
        await client.candidates("needle", ASKED)
    await client.aclose()


async def test_a_cancelled_search_leaves_no_request_and_no_task(one_each: None) -> None:
    gated = Gated()
    client = client_of(gated)
    before = asyncio.all_tasks()
    search = asyncio.create_task(client.candidates("needle", ASKED))
    await gated.until_open(0, 1)
    search.cancel()
    with pytest.raises(asyncio.CancelledError):
        await search
    assert gated.open == set()
    assert gated.cancelled >= {0, 1}
    assert asyncio.all_tasks() == before
    await client.aclose()
