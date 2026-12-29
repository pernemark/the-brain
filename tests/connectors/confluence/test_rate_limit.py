"""A 429 in every read of every method (M06-9 criteria 2, 3, 4 and 9). Synthetic site under
``example.test``; the clock and the sleep are the test's own."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest

from brain.connectors.confluence import connector as connector_module
from brain.connectors.confluence.access_reads import SpaceGrants
from brain.connectors.confluence.connector import ConfluenceConnector
from brain.core.connector_api import FetchedItem, PermissionEvidence, PermissionUnknown, RateLimited

from .limit_support import CALLS, CANARY, ITEM, World, world
from .server import NOW, TOKEN, group, user, values
from .test_no_text_leaks import BASE_LEAKS, _clean_records, assert_clean

pytestmark = pytest.mark.anyio
WAIT = ("Retry-After", "3600")


def comparable(result: Any) -> object:
    """The result without the times the connector's clock gave."""
    if isinstance(result, PermissionEvidence):
        assert values(result)
        return values(result)
    if isinstance(result, FetchedItem):
        return result.ref, result.content, result.title, result.canonical_url
    return result


async def _plain(name: str) -> tuple[object, list[str]]:
    """What ``name`` gives without a limit, and the requests it sends."""
    w = world()
    result = await CALLS[name](w)
    return comparable(result), [url for url, _ in w.limit.asked]


async def _limited(w: World, name: str) -> RateLimited:
    with pytest.raises(RateLimited) as caught:
        await CALLS[name](w)
    assert type(caught.value) is RateLimited
    assert_clean(caught.value, [CANARY])
    return caught.value


async def test_the_site_uses_every_kind_of_read() -> None:
    asked = " ".join([url for name in CALLS for url in (await _plain(name))[1]])
    for part in (
        "/space/ALPHA",
        "/space/BETA",
        "/content/search?",
        "body.storage",
        "container.space",
        "/content/1003?expand=space%2Cancestors",
        "/content/1001/restriction/",
        "/content/1003/restriction/",
        "/content/att2001/restriction/",
        "/group/leads/member",
        "/group/staff/member",
        "/download/attachments/",
    ):
        assert part in asked, part


@pytest.mark.parametrize("name", list(CALLS))
@pytest.mark.parametrize(("headers", "wait"), [((WAIT,), 3600), ((), None)], ids=["wait", "none"])
async def test_a_limit_at_every_read(
    name: str, headers: tuple[tuple[str, str], ...], wait: int | None
) -> None:
    """Criterion 2. Mutations: ``PermissionUnknown`` in the client; swallowed in
    ``connector.permissions``; the item's own 429 as another status; a missing header slept or
    given as a number."""
    _, urls = await _plain(name)
    for number in range(len(urls)):
        w = world()
        w.limit.reset({number}, *headers)
        error = await _limited(w, name)
        assert error.retry_after == wait
        assert [url for url, _ in w.limit.asked] == urls[: number + 1]
        assert w.sleeps.slept == []


@pytest.mark.parametrize("name", list(CALLS))
@pytest.mark.parametrize(("value", "slept"), [("0", 1), ("1", 1), ("60", 60)])
async def test_a_short_wait_gives_the_same_result(name: str, value: str, slept: int) -> None:
    """Criterion 3. Mutation: no sleep before the second sending."""
    plain, urls = await _plain(name)
    for number, url in enumerate(urls):
        w = world()
        w.limit.reset({number}, ("Retry-After", value))
        result = await CALLS[name](w)
        assert comparable(result) == plain
        assert w.sleeps.slept == [slept]
        assert [u for u, _ in w.limit.asked] == [*urls[:number], url, *urls[number:]]
        first, second = (at for _, at in w.limit.asked[number : number + 2])
        assert second - first >= timedelta(seconds=slept)


@pytest.mark.parametrize("name", ["permissions page", "permissions attachment"])
async def test_evidence_is_as_old_as_the_first_sending(name: str) -> None:
    """The review of the work file: a wait never makes evidence look newer. ``read_at`` is no later
    than the first sending of the read that was limited, nor than any other read."""
    _, urls = await _plain(name)
    for number in range(len(urls)):
        w = world()
        w.limit.reset({number}, ("Retry-After", "60"))
        found = await CALLS[name](w)
        assert isinstance(found, PermissionEvidence)
        assert w.sleeps.slept == [60]
        assert found.read_at <= w.limit.asked[number][1]
        assert found.read_at <= min(at for _, at in w.limit.asked)


@pytest.mark.parametrize("name", ["fetch page", "fetch attachment"])
async def test_content_is_as_old_as_the_first_sending(name: str) -> None:
    w = world()
    w.limit.reset({0}, ("Retry-After", "60"))
    found = await CALLS[name](w)
    assert isinstance(found, FetchedItem)
    assert found.fetched_at <= w.limit.asked[0][1]


@pytest.mark.parametrize("name", list(CALLS))
async def test_61_is_not_slept(name: str) -> None:
    w = world()
    w.limit.reset({0}, ("Retry-After", "61"))
    assert (await _limited(w, name)).retry_after == 61
    assert w.sleeps.slept == []


async def test_a_date_is_waited_by_the_source_s_own_clock() -> None:
    """The site's clock is a day ahead of the connector's."""
    w = world()
    dates = (
        ("Date", "Mon, 02 Mar 2026 12:00:00 GMT"),
        ("Retry-After", "Mon, 02 Mar 2026 12:00:20 GMT"),
    )
    w.limit.reset({1}, *dates)
    await CALLS["permissions page"](w)
    assert w.sleeps.slept == [20]


@pytest.mark.parametrize("headers", [(("Retry-After", "5"), ("Retry-After", "5")), (WAIT, WAIT)])
async def test_a_repeated_header_is_no_time(headers: tuple[tuple[str, str], ...]) -> None:
    w = world()
    w.limit.reset({0}, *headers)
    assert (await _limited(w, "changes")).retry_after is None
    assert w.sleeps.slept == []


@pytest.mark.parametrize("name", list(CALLS))
async def test_the_fourth_429_of_one_request_ends_the_call(name: str) -> None:
    w = world()
    w.limit.reset(range(4), ("Retry-After", "7"))
    assert (await _limited(w, name)).retry_after == 7
    assert w.sleeps.slept == [7, 7, 7]
    assert len(w.limit.asked) == 4
    # A new call of the same connector starts at none.
    w.limit.clock.now = NOW  # a checkpoint holds the time of the call
    w.limit.reset(range(3), ("Retry-After", "7"))
    assert comparable(await CALLS[name](w)) == (await _plain(name))[0]
    assert w.sleeps.slept == [7] * 6


@pytest.mark.parametrize("name", ["discover", "permissions page", "permissions attachment"])
async def test_the_fourth_429_over_different_requests_ends_the_call(name: str) -> None:
    """Mutation: count the waits per request."""
    w = world()
    w.limit.reset({0, 2, 4, 6}, ("Retry-After", "7"))
    assert (await _limited(w, name)).retry_after == 7
    assert w.sleeps.slept == [7, 7, 7]
    asked = [url for url, _ in w.limit.asked]
    assert len(asked) == 7
    assert len(set(asked)) == 4
    w.limit.reset({0, 2, 4}, ("Retry-After", "7"))
    assert comparable(await CALLS[name](w)) == (await _plain(name))[0]


@pytest.mark.parametrize("name", list(CALLS))
async def test_a_cancellation_during_the_sleep_propagates(name: str) -> None:
    w = world()
    sleeping = asyncio.Event()

    async def sleep(seconds: float) -> None:
        sleeping.set()
        await asyncio.Event().wait()

    w.inner._sleep = sleep
    w.limit.reset({0}, ("Retry-After", "5"))
    task = asyncio.ensure_future(CALLS[name](w))
    await asyncio.wait_for(sleeping.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(w.limit.asked) == 1


async def test_each_sending_counts_towards_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Decision 5: past its own budget the call fails as before, not as a limit."""
    plain, urls = await _plain("permissions page")
    monkeypatch.setattr(connector_module, "BUDGET", len(urls) + 1)
    w = world()
    w.limit.reset({0}, ("Retry-After", "5"))
    assert comparable(await CALLS["permissions page"](w)) == plain
    w.limit.reset({0, 1}, ("Retry-After", "5"))
    with pytest.raises(PermissionUnknown):
        await CALLS["permissions page"](w)


# --- criterion 4: the injected reads --------------------------------------------------------------


class OwnLimit(RateLimited):
    def __str__(self) -> str:
        return CANARY


class Failing:
    """A ``PermissionReads`` over ``inner`` whose method ``which`` raises ``error``."""

    def __init__(self, inner: Any, which: str, error: Exception) -> None:
        self.inner, self.which, self.error = inner, which, error

    async def space_grants(self, client: Any, source: Any, space_key: str) -> SpaceGrants:
        if self.which == "space_grants":
            raise self.error
        found = await self.inner.space_grants(client, source, space_key)
        assert type(found) is SpaceGrants
        return found

    async def user_states(self, source: Any, user_keys: Sequence[str]) -> Any:
        if self.which == "user_states":
            raise self.error
        return await self.inner.user_states(source, user_keys)


@pytest.mark.parametrize("which", ["space_grants", "user_states"])
@pytest.mark.parametrize("error", [RateLimited(5), OwnLimit(5), RateLimited(), OwnLimit()])
async def test_a_limit_of_the_injected_reads(which: str, error: RateLimited) -> None:
    """Mutation: swallowed in ``guarded``. The client does not wait for them."""
    w = world()
    w.inner._reads = Failing(w.reads, which, error)
    caught = await _limited(w, "permissions attachment")
    assert caught is not error
    assert caught.retry_after == error.retry_after
    assert CANARY not in f"{caught} {caught!r} {caught.args}"
    assert w.sleeps.slept == []


@pytest.mark.parametrize("which", ["space_grants", "user_states"])
@pytest.mark.parametrize("error", [RuntimeError(CANARY), TimeoutError(), PermissionUnknown("x")])
async def test_any_other_error_of_the_injected_reads(which: str, error: Exception) -> None:
    w = world()
    w.inner._reads = Failing(w.reads, which, error)
    with pytest.raises(PermissionUnknown) as caught:
        await w.checked.permissions(w.source, ITEM)
    assert_clean(caught.value, [CANARY])


# --- criterion 9 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(CALLS))
@pytest.mark.parametrize("value", ["3600", "5", f"{CANARY} 5"])
async def test_nothing_of_the_answer_leaks(
    name: str, value: str, caplog: pytest.LogCaptureFixture
) -> None:
    leaks = [*BASE_LEAKS, TOKEN, CANARY]
    caplog.set_level(logging.DEBUG)
    w = world()
    w.limit.reset(range(4), ("Retry-After", value), ("X-Note", CANARY), ("Date", CANARY))
    error = await _limited(w, name)
    assert_clean(error, leaks)
    _clean_records(caplog.records, leaks)
    fields = [getattr(record, "fields", None) for record in caplog.records]
    assert {"status": 429} in fields


async def test_the_default_sleep_is_the_platform_s() -> None:
    w = world()
    assert ConfluenceConnector(w.reads, w.limit.clock)._sleep is asyncio.sleep
    assert group("devs") in values(await w.checked.permissions(w.source, ITEM))
    assert user("u-dan") in values(await w.checked.permissions(w.source, ITEM))
