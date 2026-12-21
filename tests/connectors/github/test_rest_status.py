"""M05-2 criterion 7: every status maps to exactly one class (and reason)."""

from __future__ import annotations

import logging

import pytest

from brain.connectors.github import (
    ApiError,
    ApiObject,
    ApiUnavailable,
    AuthFailed,
    NotModified,
    RateLimited,
)
from brain.core.connector_api import FetchRefused, ItemDenied, ItemGone
from brain.testing.fake_fetch import Exchange

from .rest_support import API, CANARY, NOW, body, ok, rig

pytestmark = pytest.mark.anyio
REPO = f"{API}/repositories/1001"
ETAG = '"synthetic-etag-1001"'
TEXT = (("Content-Type", "text/plain"),)
FAR = str(int(NOW) + 7200)

# (name, status, headers, times served, etag sent, expected class, expected reason)
CASES: list[tuple[str, int, tuple[tuple[str, str], ...], int, str | None, type, str | None]] = [
    ("304 with etag", 304, (), 1, ETAG, NotModified, None),
    ("304 without etag", 304, (), 1, None, ApiError, "status"),
    ("300", 300, TEXT, 1, None, ApiError, "status"),
    ("301 without location", 301, TEXT, 1, None, ApiError, "status"),
    ("400", 400, TEXT, 1, None, ApiError, "status"),
    ("401", 401, TEXT, 2, None, AuthFailed, None),
    ("403 plain", 403, TEXT, 1, None, ItemDenied, None),
    (
        "403 remaining 0",
        403,
        (*TEXT, ("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", FAR)),
        1,
        None,
        RateLimited,
        None,
    ),
    ("403 retry-after", 403, (*TEXT, ("Retry-After", "3600")), 1, None, RateLimited, None),
    ("404", 404, TEXT, 1, None, ItemGone, None),
    ("409", 409, TEXT, 1, None, ApiError, "status"),
    ("410", 410, TEXT, 1, None, ItemGone, None),
    ("422", 422, TEXT, 1, None, ApiError, "status"),
    ("429", 429, TEXT, 4, None, RateLimited, None),
    ("500", 500, TEXT, 3, None, ApiUnavailable, None),
    ("502", 502, TEXT, 3, None, ApiUnavailable, None),
    ("503", 503, TEXT, 3, None, ApiUnavailable, None),
    ("504", 504, TEXT, 3, None, ApiUnavailable, None),
    ("501", 501, TEXT, 1, None, ApiError, "status"),
    ("204", 204, (), 1, None, ApiError, "status"),
    ("201", 201, TEXT, 1, None, ApiError, "status"),
]


async def test_200_is_data() -> None:
    found = await rig([ok(REPO, {"id": 1001})]).client.get_object(("repositories", 1001))
    assert isinstance(found, ApiObject)
    assert found.data == {"id": 1001}


@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
async def test_status_mapping(
    case: tuple[str, int, tuple[tuple[str, str], ...], int, str | None, type, str | None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, status, headers, times, etag, expected, reason = case
    data = b"" if status in (204, 304) else body({"message": CANARY})
    built = rig([Exchange("GET", REPO, status, headers, data, times=times)])
    caplog.set_level(logging.DEBUG)
    result: object = None
    error: BaseException | None = None
    try:
        result = await built.client.get_object(("repositories", 1001), etag=etag)
    except Exception as raised:
        error = raised
    if expected is NotModified:
        assert type(result) is NotModified
        assert error is None
    else:
        assert type(error) is expected, error
        if reason is not None:
            assert getattr(error, "reason", None) == reason
        assert error is not None
        for text in (str(error), repr(error), repr(error.args)):
            assert CANARY not in text
        assert error.__cause__ is None
        assert error.__context__ is None
    assert CANARY not in repr(result)
    for record in caplog.records:
        assert CANARY not in record.getMessage()
        assert CANARY not in repr(record.__dict__)
    assert len(built.transport.sent) == times
    built.transport.assert_all_used()


async def test_one_log_record_per_failed_call(caplog: pytest.LogCaptureFixture) -> None:
    built = rig([Exchange("GET", REPO, 404, TEXT, body({"message": CANARY}))])
    caplog.set_level(logging.DEBUG, logger="brain.connectors.github")
    with pytest.raises(ItemGone):
        await built.client.get_object(("repositories", 1001))
    mine = [r for r in caplog.records if r.name == "brain.connectors.github"]
    assert len(mine) == 1
    assert mine[0].getMessage() == "github api call failed"
    fields = mine[0].__dict__["fields"]
    assert set(fields) == {"source_id", "reason", "status"}
    assert fields == {"source_id": str(built.source.id), "reason": "gone", "status": 404}


async def test_3xx_with_location_is_the_layer_redirect_limit() -> None:
    moved = Exchange("GET", REPO, 301, (("Location", f"{API}/repositories/1002"),), b"")
    built = rig([moved], fetch_max_redirects=0)
    with pytest.raises(FetchRefused) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.reason == "redirect_limit"
    assert len(built.transport.sent) == 1


async def test_rate_limited_answers_carry_retry_after() -> None:
    headers = (("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", FAR))
    built = rig([Exchange("GET", REPO, 403, headers, b"")])
    with pytest.raises(RateLimited) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.retry_after == 7201
    assert built.clock.sleeps == []
