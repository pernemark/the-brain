"""M05-2 criterion 9: bounded retries, and conditional requests on ``get_object`` only."""

from __future__ import annotations

import pytest

from brain.connectors.github import ApiError, ApiObject, ApiUnavailable, NotModified
from brain.core.connector_api import FetchFailed, FetchRefused, ItemGone
from brain.testing.fake_fetch import Exchange

from .rest_support import API, JSON, FlakyTransport, answer, body, fixture, ok, rig

pytestmark = pytest.mark.anyio
REPO = f"{API}/repositories/1001"
ETAG = '"synthetic-etag-1001"'


async def test_503_503_200_succeeds_after_1_and_4() -> None:
    built = rig([answer(REPO, 503, times=2), ok(REPO)])
    found = await built.client.get_object(("repositories", 1001))
    assert isinstance(found, ApiObject)
    assert built.clock.sleeps == [1, 4]


async def test_503_three_times_is_unavailable() -> None:
    built = rig([answer(REPO, 503, times=3)])
    with pytest.raises(ApiUnavailable) as raised:
        await built.client.get_object(("repositories", 1001))
    assert str(raised.value) == "the GitHub API is unavailable"
    assert built.clock.sleeps == [1, 4]
    assert len(built.transport.sent) == 3


@pytest.mark.parametrize("reason", ["timeout", "connect"])
async def test_fetch_failed_twice_then_200(reason: str) -> None:
    transport = FlakyTransport([ok(REPO)], [reason, reason])
    built = rig(transport)
    found = await built.client.get_object(("repositories", 1001))
    assert isinstance(found, ApiObject)
    assert transport.failed == 2
    assert built.clock.sleeps == [1, 4]


async def test_fetch_failed_three_times_propagates() -> None:
    transport = FlakyTransport([ok(REPO)], ["timeout", "connect", "timeout"])
    built = rig(transport)
    with pytest.raises(FetchFailed) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.reason == "timeout"
    assert transport.failed == 3


async def test_5xx_and_fetch_failures_share_the_retries() -> None:
    transport = FlakyTransport([answer(REPO, 502, times=2)], ["timeout"])
    built = rig(transport)
    with pytest.raises(ApiUnavailable):
        await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == [1, 4]


@pytest.mark.parametrize("reason", ["dns", "tls", "protocol", "encoding"])
async def test_other_fetch_failures_are_not_retried(reason: str) -> None:
    transport = FlakyTransport([ok(REPO)], [reason])
    built = rig(transport)
    with pytest.raises(FetchFailed) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.reason == reason
    assert built.clock.sleeps == []


async def test_fetch_refused_is_never_retried() -> None:
    moved = Exchange("GET", REPO, 302, (("Location", "http://api.github.com/x"),), b"")
    built = rig([moved])
    with pytest.raises(FetchRefused) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.reason == "redirect_downgrade"
    assert built.clock.sleeps == []
    assert len(built.transport.sent) == 1


async def test_404_is_never_retried() -> None:
    built = rig([answer(REPO, 404)])
    with pytest.raises(ItemGone):
        await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == []
    assert len(built.transport.sent) == 1


@pytest.mark.parametrize(
    "etag",
    [
        '"a b"',
        '"a\rb"',
        '"a\nb"',
        "unquoted",
        '"' + "a" * 201 + '"',
        '""',
        'w/"a"',
        '"a"x',
        b'"a"',
        1,
        '"é"',
        '"a"b"',
    ],
)
async def test_invalid_etag_is_not_sent(etag: object) -> None:
    built = rig(fixture("object_repository.json"))
    await built.client.get_object(("repositories", 1001), etag=etag)
    assert built.transport.sent[0].header("If-None-Match") is None


@pytest.mark.parametrize("etag", [ETAG, 'W/"weak-1"', '"' + "a" * 200 + '"'])
async def test_valid_etag_is_sent_and_304_is_not_modified(etag: str) -> None:
    built = rig(
        [Exchange("GET", REPO, 304, (("ETag", etag),), b"", require=(("If-None-Match", etag),))]
    )
    found = await built.client.get_object(("repositories", 1001), etag=etag)
    assert type(found) is NotModified
    assert repr(found) == "<NotModified>"
    assert not hasattr(found, "data")


async def test_returned_etag_is_passed_back_only_when_valid() -> None:
    built = rig(fixture("object_repository.json"))
    found = await built.client.get_object(("repositories", 1001))
    assert isinstance(found, ApiObject)
    assert found.etag == ETAG
    for returned in ('"a b"', "unquoted", '"' + "a" * 201 + '"'):
        built = rig([Exchange("GET", REPO, 200, (*JSON, ("ETag", returned)), body({"id": 1}))])
        found = await built.client.get_object(("repositories", 1001))
        assert isinstance(found, ApiObject)
        assert found.etag is None
    built = rig([ok(REPO)])
    found = await built.client.get_object(("repositories", 1001))
    assert isinstance(found, ApiObject)
    assert found.etag is None


async def test_nothing_is_retried_after_a_body_was_decoded() -> None:
    built = rig([Exchange("GET", REPO, 200, JSON, b"{bad", times=1)])
    with pytest.raises(ApiError):
        await built.client.get_object(("repositories", 1001))
    assert len(built.transport.sent) == 1
    assert built.clock.sleeps == []
