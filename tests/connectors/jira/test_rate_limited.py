"""A 429 ends every contract call as ``RateLimited``, or is waited out (M06-10 criteria 2 to 4, 7
and 9). Synthetic site; no test sleeps."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
from typing import Any

import pytest

from brain.connectors.jira.client import Client, Waits
from brain.connectors.jira.config import parse_config
from brain.connectors.jira.connector import JiraConnector
from brain.connectors.jira.errors import JiraTransient
from brain.core.connector_api import (
    FetchedItem,
    PermissionEvidence,
    PermissionUnknown,
    RateLimited,
    Source,
)
from brain.core.connector_refusals import CheckedBatch, CheckedDiscovery

from .limit_support import CALLS, COMMENT, ISSUE, PERMISSIONS, Bench, every_read, wait
from .server import NOW, Reads, connector, serve, source, status, user, values

pytestmark = pytest.mark.anyio
KINDS = {
    "project": r"/project/[^/?]+$",
    "search": r"/search\?",
    "issue": r"/issue/[^/?]+\?",
    "comments": r"/issue/[^/]+/comment\?",
    "comment": r"/issue/[^/]+/comment/[0-9]+$",
    "scheme": r"/permissionscheme\?",
    "levels": r"/issuesecuritylevelscheme$",
    "roles": r"/role$",
    "role": r"/project/[^/]+/role/[0-9]+$",
    "members": r"/group/member\?",
    "user by key": r"/user\?key=",
    "user by name": r"/user\?username=",
}


async def _requests(name: str) -> int:
    bench = Bench()
    await bench.run(name)
    assert bench.clock.slept == []
    return len(bench.transport.asked)


def _same(result: Any) -> object:
    """What a result says, without the times it was read at."""
    if isinstance(result, PermissionEvidence):
        return values(result)
    if isinstance(result, FetchedItem):
        return dataclasses.replace(result, fetched_at=NOW)
    if isinstance(result, CheckedDiscovery):
        return (list(result.discovery.items), list(result.discovery.collections))
    assert isinstance(result, CheckedBatch)
    return (list(result.batch.changes), result.batch.complete)


async def test_the_site_uses_every_kind_of_read() -> None:
    asked: list[str] = []
    for name in CALLS:
        bench = Bench()
        await bench.run(name)
        asked += bench.transport.urls_asked()
    for kind, pattern in KINDS.items():
        assert any(re.search(pattern, url) for url in asked), kind
    assert all(any(re.search(p, url) for p in KINDS.values()) for url in asked)


@pytest.mark.parametrize(
    ("headers", "seconds"),
    [(wait(3600), 3600), ((), None), (wait("soon"), None), ((*wait(5), *wait(5)), None)],
    ids=["an hour", "no header", "not a time", "repeated"],
)
@pytest.mark.parametrize("name", CALLS)
async def test_a_limit_at_any_read_ends_the_call(
    name: str, headers: tuple[tuple[str, str], ...], seconds: int | None
) -> None:
    """Mutations: the limit as ``PermissionUnknown``; an ``except Exception`` around
    ``permissions()``; the item's own 429 read as another status; a missing header slept."""
    for number in range(await _requests(name)):
        bench = Bench({number: headers})
        with pytest.raises(RateLimited) as caught:
            await bench.run(name)
        assert type(caught.value) is RateLimited
        assert caught.value.retry_after == seconds
        assert len(bench.transport.asked) == number + 1
        assert bench.clock.slept == []


async def test_the_connector_s_own_error_is_bare() -> None:
    """Below ``CheckedConnector``, which would hide a chain or a subclass."""
    for number in range(await _requests("permissions comment")):
        bench = Bench({number: wait(3600)})
        with pytest.raises(RateLimited) as caught:
            await JiraConnector(every_read()[1], bench.clock).permissions(bench.source, COMMENT)
        assert type(caught.value) is RateLimited
        assert caught.value.__cause__ is None
        assert caught.value.__context__ is None


@pytest.mark.parametrize(("asked", "slept"), [(0, 1), (1, 1), (60, 60)])
@pytest.mark.parametrize("name", CALLS)
async def test_a_short_wait_is_slept_and_the_result_is_the_same(
    name: str, asked: int, slept: int
) -> None:
    """Mutation: no sleep before the second sending."""
    free = Bench()
    plain = _same(await free.run(name))
    urls = free.transport.urls_asked()
    for number in range(len(urls)):
        bench = Bench({number: wait(asked)})
        assert _same(await bench.run(name)) == plain
        assert bench.clock.slept == [slept]
        assert bench.transport.urls_asked() == [*urls[: number + 1], *urls[number:]]
        first, second = bench.transport.at[number : number + 2]
        assert (second - first).total_seconds() >= slept


async def test_the_evidence_has_principals() -> None:
    """So that "the same" above says something."""
    assert values(await Bench().run("permissions project")) >= {user("u2")}
    assert values(await Bench().run("permissions issue")) == {user("u1")}
    assert values(await Bench().run("permissions comment")) == {user("u1")}


async def test_a_date_is_slept_by_the_source_s_own_clock() -> None:
    headers = (
        ("Date", "Sun, 01 Feb 2026 10:00:00 GMT"),
        ("Retry-After", "Sun, 01 Feb 2026 10:00:07 GMT"),
    )
    bench = Bench({0: headers})
    await bench.run("fetch issue")
    assert bench.clock.slept == [7]


@pytest.mark.parametrize("name", [*PERMISSIONS, "fetch project", "fetch issue", "fetch comment"])
async def test_the_read_time_is_no_later_than_the_first_sending(name: str) -> None:
    """A wait makes evidence and content older, never newer."""

    def read_at(result: Any) -> Any:
        return result.read_at if name in PERMISSIONS else result.fetched_at

    unlimited = Bench()
    plain = read_at(await unlimited.run(name))
    assert plain <= unlimited.transport.at[0]
    for number in range(await _requests(name)):
        bench = Bench({number: wait(60), number + 1: wait(60)})
        found = read_at(await bench.run(name))
        assert bench.clock.slept == [60, 60]
        assert found <= bench.transport.at[number]
        assert found == plain


async def test_a_wait_over_a_minute_is_not_slept() -> None:
    """Mutation: drop the bound of 60."""
    bench = Bench({1: wait(61)})
    with pytest.raises(RateLimited) as caught:
        await bench.run("permissions issue")
    assert caught.value.retry_after == 61
    assert bench.clock.slept == []


async def _fourth(name: str, *numbers: int) -> None:
    bench = Bench({number: wait(2) for number in numbers})
    with pytest.raises(RateLimited) as caught:
        await bench.run(name)
    assert caught.value.retry_after == 2
    assert bench.clock.slept == [2, 2, 2]
    assert len(bench.transport.asked) == numbers[-1] + 1


@pytest.mark.parametrize("name", CALLS)
async def test_the_fourth_limit_of_one_request_ends_the_call(name: str) -> None:
    """Mutation: drop the bound of 3."""
    await _fourth(name, 0, 1, 2, 3)


@pytest.mark.parametrize("name", ["discover", "changes", *PERMISSIONS])
async def test_the_fourth_limit_on_different_requests_ends_the_call(name: str) -> None:
    """Mutations: count per request, or per client (``changes`` has two)."""
    assert await _requests(name) >= 4
    await _fourth(name, 0, 2, 4, 6)


async def test_a_new_call_starts_at_none() -> None:
    bench = Bench({n: wait(2) for n in (0, 1, 2, 4, 5, 6)})
    await bench.run("fetch project")
    await bench.run("fetch project")
    assert bench.clock.slept == [2] * 6


async def test_a_cancellation_during_the_sleep_propagates() -> None:
    bench = Bench({0: wait(30)})
    sleeping = asyncio.Event()

    async def sleep(seconds: float) -> None:
        sleeping.set()
        await asyncio.Event().wait()

    checked = connector(every_read()[1], bench.clock, sleep)
    task = asyncio.ensure_future(checked.permissions(bench.source, ISSUE))
    await asyncio.wait_for(sleeping.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(bench.transport.asked) == 1


async def test_each_sending_counts_towards_the_budget() -> None:
    """Decision 5: past its own budget a call fails as before."""
    bench = Bench({0: wait(1), 1: wait(1)})
    config = parse_config(bench.source.config)
    waits = Waits(bench.clock, bench.clock.sleep)
    client = Client(bench.source, config, "permissions", waits, 2)
    with pytest.raises(PermissionUnknown):
        await client.get(("project", "10000"))
    assert len(bench.transport.asked) == 2
    client = Client(bench.source, config, "permissions", waits, 1)
    assert await client.get(("project", "10000")) is not None


class OwnLimit(RateLimited):
    def __str__(self) -> str:
        return "JIRA-CANARY-97"


class FailingReads(Reads):
    def __init__(self, error: Exception, at: str) -> None:
        super().__init__(levels=every_read()[1].levels)
        self.error, self.failing = error, at

    async def level_grants(self, source: Source, project_id: str, level_id: str) -> Any:
        if self.failing == "level":
            raise self.error
        return await super().level_grants(source, project_id, level_id)

    async def site(self, source: Source) -> Any:
        if self.failing == "site":
            raise self.error
        return await super().site(source)


@pytest.mark.parametrize("at", ["level", "site"])
@pytest.mark.parametrize("seconds", [None, 5, 3600])
@pytest.mark.parametrize("kind", [RateLimited, OwnLimit])
async def test_injected_reads_pass_a_limit_on(
    kind: type[RateLimited], seconds: int | None, at: str
) -> None:
    """Mutation: an ``except Exception`` around ``permissions()``. Its wait is never slept."""
    given = source(serve(every_read()[0]), "ALPHA")
    with pytest.raises(RateLimited) as caught:
        await connector(FailingReads(kind(seconds), at)).permissions(given, ISSUE)
    assert type(caught.value) is RateLimited
    assert caught.value.retry_after == seconds
    assert "CANARY" not in f"{caught.value} {caught.value!r}"


@pytest.mark.parametrize("at", ["level", "site"])
@pytest.mark.parametrize("error", [PermissionUnknown("no"), JiraTransient("server_error")])
async def test_injected_reads_with_another_error(error: Exception, at: str) -> None:
    given = source(serve(every_read()[0]), "ALPHA")
    with pytest.raises(type(error)):
        await connector(FailingReads(error, at)).permissions(given, ISSUE)


@pytest.mark.parametrize("code", [500, 502, 503])
@pytest.mark.parametrize("name", CALLS)
async def test_a_server_error_with_a_wait_is_no_limit(name: str, code: int) -> None:
    """Criterion 7. Mutation: take a 503 as a limit."""
    free = Bench()
    await free.run(name)
    url = free.transport.urls_asked()[0]
    failing = dataclasses.replace(status(url, code), headers=wait(5))
    bench = Bench()
    bench.transport.exchanges.insert(0, failing)
    with pytest.raises(PermissionUnknown if name in PERMISSIONS else JiraTransient):
        await bench.run(name)
    assert bench.clock.slept == []
    assert len(bench.transport.asked) == 1


async def test_nothing_of_the_answer_leaks(caplog: pytest.LogCaptureFixture) -> None:
    """Criterion 9: the 429's body and one header hold a canary, and here ``Retry-After`` too."""
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []
    for name in CALLS:
        for headers in (wait("JIRA-CANARY-96"), wait(4321)):
            bench = Bench({0: headers})
            with pytest.raises(RateLimited) as caught:
                await bench.run(name)
            error = caught.value
            assert error.__cause__ is None
            assert error.__context__ is None
            seen += [str(error), repr(error), repr(error.args)]
        bench = Bench({0: wait(43)})
        await bench.run(name)
    seen.append(repr(Waits(bench.clock, bench.clock.sleep)))
    answered = [r for r in caplog.records if r.getMessage() == "jira answered"]
    assert len(answered) == 3 * len(CALLS)
    for record in answered:
        assert getattr(record, "fields", None) == {"status": 429}
    for record in caplog.records:
        seen.append(f"{record.getMessage()} {record.args} {getattr(record, 'fields', '')}")
    text = " ".join(seen)
    assert "CANARY" not in text
    assert "4321" not in text
